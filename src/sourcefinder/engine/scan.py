"""One scan: discover a store, process its listings, keep every step on disk.

The database is the work queue. Discovery writes pages into it, workers read unprocessed
listings from it, and a listing counts as done only when its result is stored. Closing the app
or losing power therefore costs at most the listings that were in flight.

Every listing is searched on Amazon first, with what the store's list says about it. eBay and
Google let the app in for a few dozen pages at a time, so they only get the listings that this
search has not settled. That second look takes place beside the search and never holds it up.
"""

from __future__ import annotations

import asyncio
import logging
import math
import sqlite3
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from concurrent.futures import Executor, ThreadPoolExecutor
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any
from weakref import WeakValueDictionary

from ..config import AppConfig
from ..db.codec import picture_key
from ..db.reuse import Reuse, rules_of
from ..db.store import Counts, FinishedListing, Look, PendingListing, Store
from ..identifiers import normalize_gtin
from ..interfaces import (
    CAP_IDENTIFIER,
    CAP_IMAGE,
    CAP_KEYWORD,
    CAP_PRODUCT,
    CandidateProvider,
    HidesResults,
    InvalidResponse,
    ListingProvider,
    Matcher,
    ProviderError,
    ProviderUnavailable,
    SellerNotFound,
)
from ..models import (
    VERSIONS,
    Candidate,
    Evidence,
    Issue,
    Listing,
    MatchJob,
    MatchResult,
    MatchStatus,
    Partition,
    PartitionStatus,
    ScanProgress,
    ScanState,
    SearchMode,
    Usage,
)
from .batcher import Batcher
from .gate import Outage, ProviderGate, Suspend
from .words import covers, words_of

log = logging.getLogger(__name__)

_DAY = 86400
_FEED = 256
_FLUSH_EVERY = 0.3
_FLUSH_SIZE = 200
_PUBLISH_EVERY = 0.25
#: The time estimate looks back this far.
_RATE_WINDOW = 300.0
_POLL = 0.5
#: How often to look whether the user has answered a site's question.
_LOOK_EVERY = 2.0
#: A page can take half a minute, plus its place in the provider's queue. After this it hangs.
_CALL_TIMEOUT = 300.0
#: With the growing pauses after a block, this spans half a day.
_MAX_FRUITLESS = 14
#: A listing whose page fails so often is given up, even if nothing else shows that the line works.
#: Unless more than a few of them fail: then it is the line.
_MOST_FAILURES, _FEW_FAILING = 4, 3
#: A page of the store's list stands for up to 240 products. If it fails, it gets this many more
#: tries, with pauses of one minute, two minutes and so on.
_LIST_TRIES, _LIST_PAUSE = 5, 60.0
#: The database may be locked by a virus scanner or a backup, or the disk may be full for a while.
_WRITE_PAUSES = (1.0, 5.0, 15.0, 60.0, 300.0)
#: How often the log says how far the scan is.
_REPORT_EVERY = 300.0
#: So long the browser stays open for the user to answer a site's question, before the next
#: store gets it.
_PATIENCE = 300.0
#: Amazon pages opened for one listing to settle its size, colour or pack count, at most.
_PRODUCT_PAGES = 3
#: So many products versions before 0.4 kept of a result page.
_OLD_RESULTS = 10
#: Once everything has been searched, a site that turns the app away so often in a row gets no
#: more second looks in this run. With the growing pauses these are about three hours.
_MOST_REFUSALS = 5
#: How many tries a second look gets if a page fails, and the first pause, which doubles. Others go
#: first.
_SECOND_LOOK_TRIES, _ANOTHER_TRY = 4, 15.0
#: How often the second look asks again for listings if there were none.
_LOOK_FOR_WORK = 2.0
#: Listings that the second look reads from the database at once: few, as the best ones may
#: still come, but more if they are gone within ``_LOOK_FOR_WORK`` seconds.
_FEW, _MANY = 16, 1024

_CAPABILITIES = {
    SearchMode.CASCADE: {CAP_IDENTIFIER, CAP_KEYWORD, CAP_IMAGE, CAP_PRODUCT},
    SearchMode.IMAGE: {CAP_IMAGE},
}


type _Request = Callable[[], Awaitable[list[Candidate]]]


class _Pace:
    """Seconds per page of one site, measured over the last minutes."""

    def __init__(self) -> None:
        self._samples: deque[tuple[float, int]] = deque()
        self.seconds: float | None = None

    def measure(self, requests: int) -> None:
        now = time.monotonic()
        self._samples.append((now, requests))
        while now - self._samples[0][0] > _RATE_WINDOW:
            self._samples.popleft()
        since, before = self._samples[0]
        if requests - before >= 5 and now - since >= 3:
            self.seconds = (now - since) / (requests - before)

    def interrupt(self) -> None:
        """A pause or a block says nothing about the pace. The last figure stays."""
        self._samples.clear()


@dataclass(frozen=True, slots=True)
class Outcome:
    state: ScanState
    message: str = ""
    issue: Issue | None = None
    #: For QUEUED: when it is worth going on with this scan (``time.monotonic``).
    again_at: float = 0.0
    #: For QUEUED: whether only second looks are left, so that other stores come first.
    searched: bool = False


_NAMES = {Look.TITLE: "Amazon", Look.PAGE: "eBay", Look.PICTURE: "Google"}


class _StepAside(Exception):
    """Another store has work to do that comes first."""

    def __init__(self, outcome: Outcome) -> None:
        super().__init__(outcome.message)
        self.outcome = outcome


@dataclass(slots=True)
class _SecondLook:
    """The listings that one site may still settle."""

    look: Look
    gate: ProviderGate[Any]
    #: So many at the same time.
    limit: int
    waiting: deque[PendingListing] = field(default_factory=deque)
    active: int = 0
    #: How many listings to read from the database, and when they were read last.
    batch: int = _FEW
    read_at: float = 0.0
    #: The site's last refusal, how many came in a row, and its last answer.
    refusal: Suspend | None = None
    refusals: int = 0
    answered: float = 0.0
    #: Why there are no more looks in this run.
    closed: Suspend | None = None


class ScanRun:
    def __init__(
        self,
        store: Store,
        scan_id: int,
        config: AppConfig,
        listing_provider: ListingProvider,
        candidate_providers: Sequence[CandidateProvider],
        matcher: Matcher,
        publish: Callable[[ScanProgress], None],
        *,
        outages: dict[str, Outage] | None = None,
        others_ready: Callable[[], bool] = lambda: False,
    ) -> None:
        """``outages`` holds what earlier scans know about blocked sites, by provider name.

        ``others_ready`` says whether another store could run while this one waits.
        """
        self._store = store
        self._scan = store.scan(scan_id)
        self._config = config
        self._matcher = matcher
        self._publish = publish
        self._outages = {} if outages is None else outages
        self._others_ready = others_ready

        self._running = asyncio.Event()
        self._running.set()
        self._source_gate = self._gate(listing_provider)
        self._listings = listing_provider
        limit = 0 if self._scan.demo else config.search.searches_per_scan_limit
        used = _CAPABILITIES[self._scan.mode]
        if self._scan.mode is SearchMode.CASCADE and not config.search.use_lens:
            used = used - {CAP_IMAGE}
        #: Providers this scan's mode has no use for are closed with the others, never called.
        self._idle_providers = [p for p in candidate_providers if not p.capabilities & used]
        self._gates = [self._gate(p, limit) for p in candidate_providers if p.capabilities & used]
        self._all_gates: list[ProviderGate[Any]] = [self._source_gate, *self._gates]
        self._reuse = self._reuse_rules()
        text = [g for g in self._gates if g.provider.capabilities & {CAP_KEYWORD, CAP_IDENTIFIER}]
        #: Whether the picture search is the only one there is.
        self._by_picture_only = self._scan.mode is SearchMode.IMAGE or not text
        #: The sites of the first search, which every listing gets.
        self._first_gates = self._gates if self._by_picture_only else text
        self._sites = [] if self._by_picture_only else self._second_looks()

        #: SQLite and GPU work each get one thread; reads for progress must not wait for writes.
        self._writer = ThreadPoolExecutor(1, "db-writer")
        self._reader = ThreadPoolExecutor(1, "db-reader")
        #: Looking for a title takes some milliseconds, which should not hold up the progress.
        self._finder = ThreadPoolExecutor(1, "db-finder")
        self._match_thread = ThreadPoolExecutor(1, "matcher")

        self._enricher = Batcher(
            self._enrich_batch,
            listing_provider.enrich_batch_size,
            delay=0.1,
            parallel=listing_provider.concurrency,
        )
        self._code_lookups = {
            gate.name: Batcher(
                partial(self._identifier_batch, gate),
                gate.provider.identifier_batch_size,
                delay=0.15,
                parallel=gate.provider.concurrency,
            )
            for gate in self._with(CAP_IDENTIFIER)
        }
        #: As many calls as the gate lets through. The others wait here, where they can still do
        #: without their page.
        self._turns = {
            gate.name: asyncio.Semaphore(max(1, gate.provider.concurrency)) for gate in self._gates
        }
        #: One lock per question that is being asked, so that the next one finds the answer.
        self._asking: WeakValueDictionary[tuple[str, str, str], asyncio.Lock] = (
            WeakValueDictionary()
        )
        self._decider = Batcher(
            self._match_batch, max(16, config.matching.image_batch_size), delay=0.02, parallel=1
        )

        self._discovery_done = self._scan.discovery_done
        self._discovery_error: ProviderError | None = None
        #: Why the store could not be read further, if the user has to act.
        self._discovery_suspended: Suspend | None = None
        self._new_listings = asyncio.Event()
        self._pages = 0
        self._finished: list[FinishedListing] = []
        self._paces = {gate.name: _Pace() for gate in self._all_gates}
        self._used_before = {g.name: g.provider.usage().requests for g in self._all_gates}
        #: Listings whose first search is over.
        self._text_done = 0
        #: Products behind hidden results of the picture search, by picture address.
        self._opened: dict[str, list[Candidate]] = {}
        #: Listings whose product was on a result page that had been loaded for another one.
        self._already_loaded = 0
        #: Set while no listing waits for its first search.
        self._all_searched = asyncio.Event()
        #: Set whenever a second look is over.
        self._looked = asyncio.Event()
        #: The second looks that this run has taken, by listing row.
        self._taken: dict[int, Look] = {}
        #: Listings that are getting a second look, until its result is stored.
        self._busy: set[int] = set()
        #: When the result of a second look was stored. Whoever has read the listing before that
        #: knows an old state.
        self._renewed: dict[int, float] = {}
        #: Second looks that have to wait, and until when.
        self._later: dict[tuple[int, Look], float] = {}
        #: Whether only second looks are left, and no site lets the app in.
        self._shut_out = False
        self._expected: int | None = None
        self._active: set[asyncio.Task[None]] = set()
        #: Whether listings were put back because of trouble that passes.
        self._deferred = False
        #: Listings whose page failed: how often, and since when others might have got through.
        self._failed: dict[int, tuple[int, float]] = {}
        #: Why the last listing was put back.
        self._trouble: Suspend | None = None
        #: Rounds in a row that got nowhere.
        self._fruitless = 0
        #: Set at the end, when there is no time left for second tries.
        self._closing = False
        self._searched_before = -1
        self._searched_total = 0

    # ----------------------------------------------------------------- setup

    def _gate[P: ListingProvider | CandidateProvider](
        self, provider: P, limit: int = 0
    ) -> ProviderGate[P]:
        left = None
        if limit > 0:
            used = self._store.usage_of_scan(self._scan.id, provider.name).requests
            left = max(0, limit - used)
        return ProviderGate(
            provider,
            self._running,
            max_attempts=self._config.engine.max_attempts,
            requests_left=left,
            outage=self._outages.setdefault(provider.name, Outage()),
        )

    def _reuse_rules(self) -> Reuse:
        asked = [self._scan.mode, *sorted(gate.name for gate in self._gates)]
        if self._scan.mode is SearchMode.CASCADE and self._config.search.read_item_pages:
            asked.append("item_pages_if_needed")
        if self._with(CAP_PRODUCT):
            asked.append("versions")
        return Reuse(
            source=self._scan.source,
            rules=rules_of(self._matcher.version, self._config.matching),
            search="+".join(asked),
            no_match_after=time.time() - self._config.engine.reuse_no_match_days * _DAY,
        )

    def _second_looks(self) -> list[_SecondLook]:
        sites = []
        if titles := self._with(CAP_KEYWORD):
            gate = titles[0]
            sites.append(_SecondLook(Look.TITLE, gate, gate.provider.concurrency + 1))
        if self._config.search.read_item_pages:
            source = self._listings
            limit = source.concurrency * source.enrich_batch_size + 1
            sites.append(_SecondLook(Look.PAGE, self._source_gate, limit))
        if pictures := self._with(CAP_IMAGE):
            gate = pictures[0]
            sites.append(_SecondLook(Look.PICTURE, gate, gate.provider.concurrency + 1))
        return sites

    def _with(self, capability: str) -> list[ProviderGate[CandidateProvider]]:
        return [g for g in self._gates if capability in g.provider.capabilities]

    async def _in[T](self, executor: Executor, work: Callable[..., T], *args: object) -> T:
        return await asyncio.get_running_loop().run_in_executor(executor, work, *args)

    async def _write[T](self, work: Callable[..., T], *args: object) -> T:
        """Change the database. Every change is made completely or not at all, so it can be
        repeated."""
        for pause in _WRITE_PAUSES:
            try:
                return await self._in(self._writer, work, *args)
            except sqlite3.OperationalError as exc:
                if self._closing:
                    raise
                log.warning("The database cannot be written (%s), again in %.0f s", exc, pause)
                await asyncio.sleep(pause)
        return await self._in(self._writer, work, *args)

    # ----------------------------------------------------------------- control

    @property
    def scan_id(self) -> int:
        return self._scan.id

    def pause(self) -> None:
        self._running.clear()
        for pace in self._paces.values():
            pace.interrupt()

    def resume(self) -> None:
        """Continue after a pause, and end every wait for a provider."""
        for gate in self._all_gates:
            gate.retry_now()
        self._later.clear()
        for site in self._sites:
            site.refusals = 0
            if site.closed is not None and site.closed.until is not None:
                site.closed = None
        self._running.set()

    def live_usage(self) -> list[Usage]:
        return [gate.provider.usage() for gate in self._all_gates]

    async def run(self) -> Outcome:
        """Work until the scan is complete, suspended or cancelled."""
        helpers = [
            asyncio.create_task(self._flush_loop()),
            asyncio.create_task(self._publish_loop()),
            asyncio.create_task(self._look_for_answers()),
        ]
        try:
            # What an earlier run could not search gets its turn now.
            await self._write(self._store.requeue, self.scan_id, False)
            async with asyncio.TaskGroup() as group:
                group.create_task(self._discover())
                group.create_task(self._work())
                if self._sites:
                    group.create_task(self._look_twice())
            return await self._conclude()
        except ExceptionGroup as errors:
            cause = _first(errors)
            if isinstance(cause, _StepAside):
                return cause.outcome
            if not isinstance(cause, Suspend):
                raise cause from None
            return Outcome(ScanState.PAUSED, str(cause), cause.issue)
        finally:
            for task in helpers:
                task.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)
            await self._close()

    async def _look_for_answers(self) -> None:
        while True:
            await asyncio.sleep(_LOOK_EVERY)
            for gate in self._all_gates:
                if await gate.notice_answer():
                    self._later.clear()

    async def _conclude(self) -> Outcome:
        await self._flush()
        if (suspended := self._discovery_suspended) is not None:
            return Outcome(ScanState.PAUSED, str(suspended), suspended.issue)
        if self._discovery_error is not None:
            issue = (
                Issue.INVALID_STORE
                if isinstance(self._discovery_error, SellerNotFound)
                else Issue.UNKNOWN
            )
            return Outcome(ScanState.FAILED, str(self._discovery_error), issue)
        counts = await self._in(self._reader, self._store.counts, [self.scan_id])
        scan = await self._in(self._reader, self._store.scan, self.scan_id)
        notes: list[str] = []
        reason: Suspend | None = None
        if not counts.discovered:
            notes.append("No listings were found.")
        elif not scan.coverage_complete:
            notes.append("Part of the store is missing.")
        if counts.unsearched:
            reason = self._search_off()
            notes.append(f"{counts.unsearched:,} products were not searched. {reason}")
        if counts.errors:
            notes.append(f"{counts.errors:,} products failed and can be tried again.")
        if counts.second_look:
            closed = [s for s in self._sites if s.closed is not None]
            names = " and ".join(_NAMES[s.look] for s in closed)
            notes.append(
                f"{counts.second_look:,} uncertain products got no second look, because"
                f" {names or 'the scan'} {'did not let the app in' if names else 'ended early'}."
            )
            log.info("Scan %d: %s", self.scan_id, " ".join(str(s.closed) for s in closed))
        return Outcome(ScanState.COMPLETED, " ".join(notes), reason.issue if reason else None)

    def _search_off(self) -> Suspend:
        """Why listings were left unsearched."""
        for gate in self._first_gates:
            if gate.suspended is not None:
                return gate.suspended
        if self._trouble is not None:
            return self._trouble
        return Suspend(Issue.NOT_CONFIGURED, "No search is turned on for this mode.", None)

    async def _close(self) -> None:
        batchers: list[Batcher[Any, Any]] = [
            self._enricher,
            self._decider,
            *self._code_lookups.values(),
        ]
        self._closing = True
        await asyncio.gather(*(b.aclose() for b in batchers))
        try:
            await self._flush()
        except sqlite3.Error:
            log.exception("The last results could not be stored")
        providers: list[ListingProvider | CandidateProvider] = [
            self._listings,
            *(g.provider for g in self._gates),
            *self._idle_providers,
        ]
        for provider in providers:
            try:
                await provider.aclose()
            except Exception:
                log.exception("Closing %s failed", provider.name)
        for executor in (self._match_thread, self._finder, self._reader, self._writer):
            await asyncio.to_thread(executor.shutdown)

    # ----------------------------------------------------------------- discovery

    async def _discover(self) -> None:
        if self._discovery_done:
            return
        failures, pages = 0, self._pages
        while True:
            try:
                await self._read_store(await self._seller())
            except Suspend as exc:
                if exc.until is not None:
                    # What has been found so far is being searched in the meantime.
                    await self._back([self._source_gate])
                    continue
                self._discovery_suspended = exc
            except (ProviderUnavailable, InvalidResponse) as exc:
                failures = failures + 1 if self._pages == pages else 1
                pages = self._pages
                # If not even the first page can be read, the user should learn that soon.
                patient = pages > 0 or isinstance(exc, ProviderUnavailable)
                if patient and failures <= _LIST_TRIES:
                    log.info("The store's list is tried again in %d min", failures)
                    await asyncio.sleep(_LIST_PAUSE * failures)
                    continue
                self._discovery_error = exc
            except ProviderError as exc:
                log.warning("Discovery ended early: %s", exc)
                self._discovery_error = exc
            break
        partitions = await self._in(self._reader, self._store.partitions, self.scan_id)
        await self._write(
            partial(
                self._store.update_scan,
                self.scan_id,
                discovery_done=not (self._discovery_suspended or self._discovery_error),
                coverage_complete=bool(partitions)
                and all(
                    p.status in (PartitionStatus.COMPLETE, PartitionStatus.SPLIT)
                    for p in partitions
                ),
            ),
        )
        self._discovery_done = True
        self._new_listings.set()

    async def _seller(self) -> str:
        if (seller := self._scan.seller_ref) is None:
            text = self._scan.input_text
            seller = await self._source_gate.call(
                partial(self._listings.resolve_seller, text), _CALL_TIMEOUT
            )
            self._scan = replace(self._scan, seller_ref=seller)
            await self._write(partial(self._store.update_scan, self.scan_id, seller_ref=seller))
        return seller

    async def _read_store(self, seller: str) -> None:
        """Read every page. Give up only when an error repeats without any page in between."""
        while True:
            before = self._pages
            try:
                return await self._source_gate.call(partial(self._read_pages, seller))
            except (InvalidResponse, ProviderUnavailable):
                if self._pages == before:
                    raise

    async def _read_pages(self, seller: str) -> None:
        known = {
            p.key: p for p in await self._in(self._reader, self._store.partitions, self.scan_id)
        }
        max_age = self._listings.policy().max_age_seconds
        reuse = None if self._scan.full else self._reuse
        pages = self._listings.discover(seller, list(known.values()))
        async with AsyncExitStack() as cleanup:
            if (close := getattr(pages, "aclose", None)) is not None:
                cleanup.push_async_callback(close)
            async for listings, partition in pages:
                await self._write(
                    self._store.save_page,
                    self.scan_id,
                    listings,
                    partition,
                    max_age,
                    reuse,
                )
                if not known.keys() - {partition.key} and listings and listings[0].seller:
                    label = listings[0].seller
                    await self._write(partial(self._store.update_scan, self.scan_id, label=label))
                known[partition.key] = partition
                self._expected = _expected_total(known.values())
                self._pages += 1
                self._source_gate.succeeded()
                self._new_listings.set()
                await self._source_gate.ready()

    # ----------------------------------------------------------------- work

    async def _work(self) -> None:
        """The first search: feed unprocessed listings to a bounded number of workers.

        New and changed ones come first. Those that were searched without success a while ago
        get their next try once the whole store has been read and nothing else is waiting.
        """
        slots = asyncio.Semaphore(self._config.engine.listing_concurrency)
        last_row, due = 0, False
        async with asyncio.TaskGroup() as workers:
            while True:
                discovery_done = self._discovery_done
                self._new_listings.clear()
                items = await self._in(
                    self._reader, self._store.pending, self.scan_id, last_row, _FEED, due
                )
                if not items:
                    if not discovery_done:
                        await self._new_listings.wait()
                    elif not due:
                        last_row, due = 0, True
                    elif self._active:
                        await asyncio.wait(self._active)
                    elif not await self._another_round():
                        self._all_searched.set()
                        self._looked.set()
                        return
                    else:
                        last_row, due = 0, False
                    continue
                last_row = items[-1].row
                for item in items:
                    await self._running.wait()
                    await self._search_possible()
                    await slots.acquire()
                    task = workers.create_task(self._process(item))
                    self._active.add(task)
                    task.add_done_callback(self._active.discard)
                    task.add_done_callback(lambda _: slots.release())

    async def _another_round(self) -> bool:
        """At the end of the queue: whether listings that were put back can be tried again."""
        await self._flush()
        if self._deferred:
            self._fruitless = (
                0 if self._searched_total > self._searched_before else (self._fruitless + 1)
            )
            self._searched_before = self._searched_total
            away = [g for g in self._first_gates if g.suspended_for_now]
            # A site that has refused every store so far does not get as many tries from each.
            hopeless = bool(away) and all(g.blocks > _MAX_FRUITLESS for g in away)
            if self._fruitless < _MAX_FRUITLESS and not hopeless:
                await self._back(away)
                self._deferred = False
                await self._write(self._store.requeue, self.scan_id, False)
        # ``retry_failed`` may have queued listings during the scan as well.
        return bool(await self._in(self._reader, self._store.pending, self.scan_id, 0, 1))

    async def _search_possible(self) -> None:
        """Hold the listings back while the sites of the first search are out of reach."""
        since = time.monotonic()
        while self._first_gates and all(g.suspended_for_now for g in self._first_gates):
            await self._step_aside(self._first_gates, since)
            await asyncio.sleep(_POLL)

    async def _back(self, gates: Sequence[ProviderGate[Any]]) -> None:
        """Wait until one of the suspended ``gates`` may be tried again."""
        since = time.monotonic()
        while gates and all(g.suspended_for_now for g in gates):
            await self._step_aside(gates, since)
            await asyncio.sleep(_POLL)

    async def _step_aside(self, gates: Sequence[ProviderGate[Any]], since: float) -> None:
        """Leave the run to another store if all that is missing here are blocked search sites.

        While the listing source itself is out of reach, no other store would get any further.
        """
        away = [s for g in gates if (s := g.suspended) is not None]
        if (
            time.monotonic() - since < _PATIENCE
            or not self._running.is_set()
            or self._active
            or any(site.active for site in self._sites)
            or not self._discovery_done
            or self._discovery_error is not None
            or self._discovery_suspended is not None
            or self._source_gate.suspended is not None
            or len(away) < len(gates)
            or any(
                s.issue not in (Issue.BLOCKED, Issue.RATE_LIMITED) or s.until is None for s in away
            )
            or not self._others_ready()
        ):
            return
        await self._flush()
        if self._deferred:
            await self._write(self._store.requeue, self.scan_id, False)
        first = min(away, key=lambda s: s.until or 0.0)
        raise _StepAside(
            Outcome(ScanState.QUEUED, str(first), Issue.BLOCKED, again_at=first.until or 0.0)
        )

    def _needs_details(self, listing: Listing) -> bool:
        return not listing.enriched and any(s.look is Look.PAGE for s in self._sites)

    def _oldest_answer(self, item: PendingListing) -> float:
        """An answer from the cache counts for this listing if it was given after this time."""
        if self._scan.full:
            return self._scan.created_at.timestamp()
        # A known listing needs another decision, not another search.
        return 0.0 if item.known else self._reuse.no_match_after

    async def _process(self, item: PendingListing) -> None:
        """The first search for a listing. Its result counts, whatever may come after it.

        A search service that is out of quota does not end the scan: the listing stays open for
        the user, or for a later retry.
        """
        started = time.monotonic()
        search = _Search(self, item, lenient=item.row in self._failed)
        searched, looks = bool(self._gates), Look.NONE
        result = _not_found(item.listing.listing_id, "")
        try:
            if self._by_picture_only:
                await search.search_picture()
            else:
                await search.search_title()
            if (missing := search.missing) is not None and not search.exact:
                searched, self._trouble = False, missing
                self._deferred |= missing.until is not None
            result = search.conclude(str(missing or self._search_off()) if not searched else None)
            looks = search.looks_left()
        except (ProviderUnavailable, InvalidResponse) as exc:
            if self._is_at_fault(item.row, started, exc):
                result = _error(item.listing.listing_id, str(exc))
            else:  # the others go first, and it gets another try at the end
                self._deferred, searched = True, False
                self._trouble = Suspend(Issue.OFFLINE, str(exc), None)
                result = _not_found(item.listing.listing_id, str(exc))
        except ProviderError as exc:
            result = _error(item.listing.listing_id, str(exc))
        except Exception as exc:
            log.exception("Listing %s failed", item.listing.listing_id)
            result = _error(item.listing.listing_id, f"Unexpected error: {type(exc).__name__}")
        self._text_done += 1
        self._save(item, search.listing, result, searched, looks)

    def _is_at_fault(self, row: int, started: float, exc: ProviderError) -> bool:
        """Whether a listing is the trouble, not the line: it fails while others get through."""
        times, since = self._failed.get(row, (0, math.inf))
        # An answer that cannot be read is no matter of the line, so only the listing counts.
        now = started if isinstance(exc, InvalidResponse) else time.monotonic()
        self._failed[row] = times + 1, min(since, now)
        answered = max((gate.last_success for gate in self._first_gates), default=0.0)
        failing = sum(since > answered for _, since in self._failed.values())
        return answered > since or (times + 1 >= _MOST_FAILURES and failing <= _FEW_FAILING)

    def _save(
        self,
        item: PendingListing,
        listing: Listing,
        result: MatchResult,
        searched: bool,
        looks: Look,
    ) -> None:
        self._finish(
            FinishedListing(
                row=item.row,
                listing_id=item.listing.listing_id,
                fingerprint=item.fingerprint,
                result=result,
                listing=listing if listing is not item.listing else None,
                searched=searched,
                looks=looks,
            )
        )

    # ----------------------------------------------------------------- second look

    async def _look_twice(self) -> None:
        """Take second looks wherever a site lets the app in, until nothing is left to do.

        This runs beside the first search. What it has not got to at the end of that goes on
        alone, unless another store still waits for its first search.
        """
        checked = 0.0
        async with asyncio.TaskGroup() as group:
            while True:
                self._looked.clear()
                await self._running.wait()
                searched = self._all_searched.is_set()
                if searched and (self._discovery_error or self._discovery_suspended):
                    if not any(site.active for site in self._sites):
                        return  # the user has to know now
                    aside = True
                else:
                    aside = searched and self._others_ready()
                at_rest = searched and not self._busy
                left = [await self._keep_busy(s, group, searched, aside) for s in self._sites]
                at_rest = at_rest and not self._busy
                if at_rest or time.monotonic() - checked >= _LOOK_FOR_WORK:
                    checked = time.monotonic()
                    if searched and await self._more_to_search():
                        self._all_searched.clear()
                        group.create_task(self._work())
                        continue
                if at_rest and not any(left):
                    return
                if at_rest and aside:
                    raise _StepAside(Outcome(ScanState.QUEUED, searched=True))
                self._shut_out = at_rest
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._looked.wait(), _POLL)

    async def _more_to_search(self) -> bool:
        """Whether ``retry_failed`` has queued listings meanwhile."""
        return bool(await self._in(self._reader, self._store.pending, self.scan_id, 0, 1))

    async def _keep_busy(
        self, site: _SecondLook, group: asyncio.TaskGroup, searched: bool, aside: bool
    ) -> bool:
        """Give ``site`` as many listings as it takes. Returns whether any are left for it."""
        if site.closed is not None:
            return False
        # The rest of the store's list and the first search come first on their sites.
        if (
            not self._discovery_done
            if site.look is Look.PAGE
            else (not searched and site.look is Look.TITLE)
        ):
            return True
        if not await self._find_work(site, last=searched and not self._busy):
            return False
        if aside or not self._lets_in(site, searched):
            return site.closed is None
        while site.waiting and site.active < site.limit:
            item = site.waiting.popleft()
            if item.row in self._busy or self._renewed.get(item.row, 0.0) >= site.read_at:
                continue
            self._busy.add(item.row)
            site.active += 1
            group.create_task(self._look_again(item, site))
        return True

    async def _find_work(self, site: _SecondLook, *, last: bool) -> bool:
        """Read listings for ``site`` if it has none. Returns whether there are any or may be.

        ``last`` says that nothing else is going on, so the answer has to be right.
        """
        now = time.monotonic()
        if site.waiting or (now - site.read_at < _POLL and site.batch == _FEW and not last):
            return True
        site.batch = min(site.batch * 2, _MANY) if now - site.read_at < _LOOK_FOR_WORK else _FEW
        site.read_at = now
        limit = site.batch + len(self._busy) + len(self._later)
        rows = await self._in(self._reader, self._store.open_looks, self.scan_id, site.look, limit)
        for item in rows:
            if item.row not in self._busy and self._later.get((item.row, site.look), 0.0) <= now:
                site.waiting.append(item)
        if not site.waiting:
            site.batch = _FEW
        return bool(rows)

    def _lets_in(self, site: _SecondLook, searched: bool) -> bool:
        """Whether ``site`` can be asked now. Gives it up if that has been in vain for hours."""
        if site.gate.last_success > site.answered:
            site.answered, site.refusals = site.gate.last_success, 0
        refusal = site.gate.suspended
        if refusal is None and site.look is not Look.PICTURE:
            refusal = self._no_text_search()
        if refusal is None:
            return True
        if refusal is not site.refusal:
            site.refusal = refusal
            site.refusals += 1
        if refusal.until is None or (searched and site.refusals > _MOST_REFUSALS):
            site.closed = refusal
        return False

    def _no_text_search(self) -> Suspend | None:
        """Without Amazon, eBay's page of a listing is of no use."""
        away = [gate.suspended for gate in self._first_gates]
        return away[0] if all(away) else None

    async def _look_again(self, item: PendingListing, site: _SecondLook) -> None:
        """Ask ``site`` about a listing that the first search has not settled.

        The answers of the first search are stored, so they cost no page. What has been found
        so far stays in the running.
        """
        failures, _ = self._failed.get(item.row, (0, 0.0))
        last = failures >= _SECOND_LOOK_TRIES - 1
        search, look, later = _Search(self, item, lenient=last), site.look, 0.0
        try:
            await search.start_with_result()
            await search.search_title(new=look is Look.TITLE)
            if not search.exact and search.missing is None:
                if look is Look.PAGE:
                    await search.read_page()
                elif look is Look.PICTURE and search.nothing:
                    await search.search_picture()
            if search.missing is None or search.exact:
                self._taken[item.row] = look | self._taken.get(item.row, Look.NONE)
                looks = search.looks_left()
                self._save(item, search.listing, search.conclude(), True, looks)
                return
            later = search.missing.until or math.inf
        except (ProviderUnavailable, InvalidResponse) as exc:
            self._failed[item.row] = failures + 1, time.monotonic()
            # A page that cannot be read twice is hardly better at the third try.
            if not last and not (failures and isinstance(exc, InvalidResponse)):
                later = time.monotonic() + _ANOTHER_TRY * 2**failures
            log.info("Second look at %s failed: %s", item.listing.listing_id, exc)
        except Suspend as exc:
            later = exc.until or math.inf
        except Exception:
            log.exception("Second look at %s failed", item.listing.listing_id)
        finally:
            site.active -= 1
            self._looked.set()
        # The result of the first search stays as it is.
        if later:
            self._later[item.row, look] = later
            if search.listing is not item.listing:
                await self._write(self._store.save_details, item.row, search.listing)
        else:
            await self._write(self._store.close_look, item.row, look)
        self._busy.discard(item.row)

    # ----------------------------------------------------------------- questions

    async def _among_loaded(self, listing: Listing, since: float) -> list[Candidate]:
        """Products of result pages loaded for other listings, if one is an exact match.

        Those pages were not searched for this listing, so a better product may be missing on
        them. Therefore only a product counts that has nearly all the words, and all the numbers.
        """
        queries = self._matcher.queries(listing)
        words = words_of(queries[0]) if queries else []
        for gate in self._with(CAP_KEYWORD) if words else ():
            found = await self._in(
                self._finder, self._store.known_products, gate.name, words, since
            )
            if not any(covers(c.title, words) for c in found):
                continue
            # The matcher sees all of them, because another version may fit as well.
            result = await self._decide(listing, found)
            best = result.candidate
            if result.status is MatchStatus.EXACT and best and covers(best.title, words):
                self._already_loaded += 1
                return found
        return []

    def _by_code(self, listing: Listing, since: float, asked: set[str]) -> Iterator[_Request]:
        codes = [c for c in self._matcher.identifiers(listing) if c not in asked]
        asked.update(codes)
        # One code after another: with most products the first one is enough.
        for code in codes:
            for gate in self._with(CAP_IDENTIFIER):
                yield partial(self._by_codes, gate, [code], since)

    def _another_title(
        self, listing: Listing, before: set[str], asked: set[str], found: bool
    ) -> list[str]:
        """What is worth asking after the listing's own page, at most one query.

        The same words in another order or a few of them less bring the same products again. So
        it takes a word that only the page has told, such as the brand or the part number. A
        broader query is worth it only if nothing was ``found`` so far.
        """
        queries = [q for q in self._matcher.queries(listing) if q not in asked]
        known = {word for query in before | asked for word in query.casefold().split()}
        news = [q for q in queries if not known.issuperset(q.casefold().split())]
        if news:
            return [min(news, key=lambda q: len(q.split()))]
        return [] if found else queries[-1:]

    async def _older_answer(self, listing: Listing, since: float) -> list[Candidate] | None:
        """Ten products, from a version before 0.4 that did not keep more of them."""
        engine = self._config.engine
        for gate in self._with(CAP_KEYWORD):
            for query in self._matcher.queries(listing)[: engine.max_keyword_queries]:
                keys = [f"{engine.results_per_search}:{query}", f"{_OLD_RESULTS}:{query}"]
                known = await self._in(
                    self._reader, self._store.cached_candidates, gate.name, "keyword", keys, since
                )
                if keys[0] not in known:
                    return known.get(keys[1])
        return None

    def _by_title(
        self, listing: Listing, since: float, asked: set[str], queries: list[str] | None = None
    ) -> Iterator[_Request]:
        engine = self._config.engine
        limit = engine.results_per_search
        if queries is None:
            queries = self._matcher.queries(listing)[: engine.max_keyword_queries]
        for query in [q for q in queries if q not in asked]:
            asked.add(query)
            for gate in self._with(CAP_KEYWORD):
                request = partial(gate.provider.by_keywords, query, limit)
                key = f"{limit}:{query}"
                loaded = partial(self._among_loaded, listing, since)
                yield partial(self._cached, gate, "keyword", key, since, request, loaded)

    def _image_requests(self, listing: Listing, since: float) -> Iterator[_Request]:
        for url in listing.image_urls[:1]:
            for gate in self._with(CAP_IMAGE):
                yield partial(self._pictures, gate, url, since)
                if isinstance(gate.provider, HidesResults):
                    yield from [partial(self._more_pictures, gate, gate.provider, url)] * 2

    async def _pictures(
        self, gate: ProviderGate[CandidateProvider], url: str, since: float
    ) -> list[Candidate]:
        key, provider = picture_key(url), gate.provider

        def unopened() -> bool:
            return isinstance(provider, HidesResults) and provider.unopened(url)

        async def ask() -> list[Candidate]:
            if unopened():  # Google has answered, only Amazon was out of reach since then
                return self._opened.get(url, [])
            found = await gate.call(partial(provider.by_image, url), _CALL_TIMEOUT)
            if unopened():
                self._opened[url] = list(found)
            else:
                await self._remember(gate, "image", {key: found})
            return found

        return await self._once(gate, "image", key, since, ask)

    async def _more_pictures(
        self, gate: ProviderGate[CandidateProvider], provider: HidesResults, url: str
    ) -> list[Candidate]:
        """What the picture search has left out, because it costs a page of the other site.

        The call goes through that site's gate: if Amazon is blocked, Google can still be asked.
        """
        if not provider.unopened(url):
            return []
        opener = next(iter(self._with(CAP_KEYWORD)), gate)
        found = await opener.call(partial(provider.more_by_image, url), _CALL_TIMEOUT)
        self._opened.setdefault(url, []).extend(found)
        await self._remember(gate, "image", {picture_key(url): self._opened[url]})
        if not provider.unopened(url):
            del self._opened[url]
        return found

    async def _pages_read(self, asins: list[str], since: float) -> list[Candidate]:
        """The versions on those product pages that are still stored."""
        found: list[Candidate] = []
        for gate in self._with(CAP_PRODUCT) if asins else ():
            pages = await self._in(
                self._reader, self._store.cached_candidates, gate.name, "product", asins, since
            )
            found += [version for page in pages.values() for version in page]
        return found

    def _by_product(self, asin: str, since: float) -> Iterator[_Request]:
        for gate in self._with(CAP_PRODUCT):
            request = partial(gate.provider.by_product, asin)
            yield partial(self._cached, gate, "product", asin, since, request)

    async def _by_codes(
        self, gate: ProviderGate[CandidateProvider], codes: list[str], since: float
    ) -> list[Candidate]:
        lookup = self._code_lookups[gate.name]
        found = await asyncio.gather(
            *(self._once(gate, "code", c, since, partial(lookup.submit, c)) for c in codes)
        )
        return [candidate for part in found for candidate in part]

    async def _decide(self, listing: Listing, candidates: list[Candidate]) -> MatchResult:
        prepared = await self._matcher.prepare(listing, candidates)
        return await self._decider.submit(MatchJob(listing, tuple(candidates), prepared))

    # ----------------------------------------------------------------- batched steps

    async def _enrich_batch(self, listings: list[Listing]) -> list[Listing]:
        return await self._source_gate.call(partial(self._listings.enrich, listings), _CALL_TIMEOUT)

    async def _identifier_batch(
        self, gate: ProviderGate[CandidateProvider], codes: list[str]
    ) -> list[list[Candidate]]:
        found = await gate.call(partial(gate.provider.by_identifiers, codes), _CALL_TIMEOUT)
        by_code: dict[str, list[Candidate]] = {code: [] for code in codes}
        for candidate in found:
            for code in {normalize_gtin(g) for g in candidate.gtins}:
                if code in by_code:
                    by_code[code].append(candidate)
        await self._remember(gate, "code", by_code)
        return [by_code[code] for code in codes]

    async def _cached(
        self,
        gate: ProviderGate[CandidateProvider],
        kind: str,
        key: str,
        since: float,
        request: _Request,
        loaded: _Request | None = None,
    ) -> list[Candidate]:
        """``loaded`` may answer without a page. It is asked when the page's turn has come: until
        then the pages of similar listings have arrived, which often stand next to each other."""

        async def ask() -> list[Candidate]:
            async with self._turns[gate.name]:
                if loaded is not None and (known := await loaded()):
                    return known
                found = await gate.call(request, _CALL_TIMEOUT)
            await self._remember(gate, kind, {key: found})
            return found

        return await self._once(gate, kind, key, since, ask)

    async def _once(
        self,
        gate: ProviderGate[CandidateProvider],
        kind: str,
        key: str,
        since: float,
        ask: _Request,
    ) -> list[Candidate]:
        """The stored answer, or a new one.

        Listings with the same question wait for each other: the first one asks, and the rest
        find its answer. If the site is blocked, the gate turns them away without a page load.
        """
        lock = self._asking.setdefault((gate.name, kind, key), asyncio.Lock())
        async with lock:
            known = await self._in(
                self._reader, self._store.cached_candidates, gate.name, kind, [key], since
            )
            return known[key] if key in known else await ask()

    async def _remember(
        self, gate: ProviderGate[CandidateProvider], kind: str, found: dict[str, list[Candidate]]
    ) -> None:
        policy = gate.provider.policy()
        if not policy.may_persist:
            return
        max_age = self._config.engine.keep_answers_days * _DAY
        if policy.max_age_seconds is not None:
            max_age = min(max_age, policy.max_age_seconds)
        loop = asyncio.get_running_loop()
        # Handed to the database at once and not taken back when the scan is stopped: the page was
        # loaded, and after Resume it would be loaded again.
        saved = loop.run_in_executor(
            self._writer, self._store.save_candidates, gate.name, kind, found, max_age
        )
        if CAP_KEYWORD in gate.provider.capabilities:
            products = [c for candidates in found.values() for c in candidates]
            saved = loop.run_in_executor(
                self._writer, self._store.save_products, gate.name, products
            )
        await asyncio.shield(saved)

    async def _match_batch(self, jobs: list[MatchJob]) -> list[MatchResult]:
        try:
            return await self._in(self._match_thread, self._matcher.match_batch, jobs)
        except Exception as exc:
            if len(jobs) == 1:
                log.exception("Matching %s failed", jobs[0].listing.listing_id)
                return [
                    _error(jobs[0].listing.listing_id, f"Matching failed: {type(exc).__name__}")
                ]
            # One bad product must not take the others down with it.
            log.warning("Batch of %d failed (%s), matching one by one", len(jobs), exc)
            return [(await self._match_batch([job]))[0] for job in jobs]

    # ----------------------------------------------------------------- results and progress

    def _finish(self, item: FinishedListing) -> None:
        self._finished.append(item)
        self._searched_total += item.searched

    async def _flush(self) -> None:
        while self._finished:
            batch, self._finished = self._finished[:_FLUSH_SIZE], self._finished[_FLUSH_SIZE:]
            try:
                await self._write(
                    self._store.save_results, self.scan_id, batch, self._reuse.version
                )
            except sqlite3.Error:
                self._finished = batch + self._finished
                raise
            for item in batch:
                if item.row in self._busy:
                    self._busy.remove(item.row)
                    self._renewed[item.row] = time.monotonic()
        for gate in self._all_gates:
            requests, tokens = gate.unrecorded_usage()
            if requests or tokens:
                await self._write(self._store.add_usage, gate.name, self.scan_id, requests, tokens)

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(_FLUSH_EVERY)
            try:
                await self._flush()
            except sqlite3.Error:
                log.exception("Results could not be stored yet")

    async def _publish_loop(self) -> None:
        reported = -_REPORT_EVERY
        while True:
            started = time.monotonic()
            try:
                self._publish(progress := await self.progress())
            except sqlite3.Error:
                log.exception("The progress could not be read")
                await asyncio.sleep(_POLL)
                continue
            if started - reported >= _REPORT_EVERY:
                reported = started
                self._report(progress)
            # Counting takes longer in very large stores: never spend more than a tenth on it.
            await asyncio.sleep(max(_PUBLISH_EVERY, 10 * (time.monotonic() - started)))

    def _report(self, p: ScanProgress) -> None:
        """A line for the log, from which the course of a scan can be told afterwards."""
        pages = ", ".join(f"{g.name} {g.provider.usage().requests}" for g in self._all_gates)
        log.info(
            "Scan %d: %s, %d of %d products done, %d matches, %d to review, %d errors, %d put back;"
            " %d in work, %d answered from pages already loaded;"
            " second looks: %d taken, %s left; requests: %s",
            p.scan_id,
            p.state,
            p.scanned,
            p.discovered,
            p.matches,
            p.review,
            p.errors,
            p.unsearched,
            len(self._active),
            self._already_loaded,
            len(self._taken),
            p.second_look,
            pages,
        )

    async def progress(self) -> ScanProgress:
        counts = await self._in(self._reader, self._store.counts, [self.scan_id])
        scan = await self._in(self._reader, self._store.scan, self.scan_id)
        state, trouble, message = ScanState.RUNNING, None, ""
        if not self._running.is_set():
            state = ScanState.PAUSED
        else:
            self._measure()
            source = self._source_gate.trouble()
            search = [gate.trouble() for gate in self._first_gates]
            found = [t for t in (source, *(g.trouble() for g in self._gates)) if t is not None]
            # What the user can do something about comes first.
            found.sort(key=lambda t: t.issue is not Issue.BLOCKED)
            if found:
                trouble = found[0]
                message = " ".join(dict.fromkeys(t.message for t in found))
            reading = not self._discovery_done and source is None
            if self._all_searched.is_set() and self._sites:
                stuck = self._shut_out
            else:
                stuck = not reading and bool(
                    (search and all(search)) or (not self._active and (source or any(search)))
                )
            if trouble and stuck:
                state = ScanState.WAITING
        return ScanProgress(
            scan_id=self.scan_id,
            state=state,
            seller=scan.label,
            demo=scan.demo,
            discovered=counts.discovered,
            scanned=counts.scanned,
            matches=counts.links,
            review=counts.review,
            errors=counts.errors,
            unsearched=counts.unsearched,
            unique_links=counts.unique_links,
            eta_seconds=self._eta(counts) if state is ScanState.RUNNING else None,
            discovery_done=scan.discovery_done,
            coverage_complete=scan.coverage_complete,
            message=message,
            issue=trouble.issue if trouble else None,
            resumes_at=trouble.resumes_at if trouble else None,
            reused=counts.reused,
            new_links=counts.new_links,
            second_look=counts.second_look,
        )

    def _eta(self, counts: Counts) -> float | None:
        """Time until the last site is done. None while it cannot be told.

        Every site has its own number of pages to go and its own pace, and they work side by side.
        """
        to_start = float(counts.discovered - counts.scanned - counts.unsearched)
        if not self._discovery_done:
            if self._expected is None or not counts.discovered:
                return None
            # The rest of the store probably has as many known listings as the part read so far.
            to_search = 1 - counts.reused / counts.discovered
            to_start += max(0, self._expected - counts.discovered) * to_search
        if self._all_searched.is_set() and to_start < 1:
            sites = [(s.gate, float(counts.looks.get(s.look, 0))) for s in self._sites]
        elif self._text_done < 10:
            return None
        else:
            # The second look goes on beside the first search, and may go on after it.
            sites = []
            for gate in self._first_gates:
                used = gate.provider.usage().requests - self._used_before[gate.name]
                sites.append((gate, used / self._text_done * to_start))
        longest = 0.0
        for gate, pages in sites:
            if pages < 1:
                continue
            if (pace := self._paces[gate.name].seconds) is None:
                return None
            wait = 0.0
            if (suspended := gate.suspended) is not None and suspended.until is not None:
                wait = max(0.0, suspended.until - time.monotonic())
            longest = max(longest, wait + pages * pace)
        return longest

    def _measure(self) -> None:
        for gate in self._all_gates:
            pace = self._paces[gate.name]
            if gate.suspended is not None:
                pace.interrupt()
            else:
                pace.measure(gate.provider.usage().requests)


class _Search:
    """The search for one listing, as far as it has got. It ends at the first exact match."""

    def __init__(self, run: ScanRun, item: PendingListing, *, lenient: bool) -> None:
        """``lenient``: a page that fails is done without."""
        self._run = run
        self._item = item
        #: With what was learned about it on the way.
        self.listing = item.listing
        self._since = run._oldest_answer(item)
        self._lenient = lenient
        self._candidates: dict[str, Candidate] = {}
        self._result: MatchResult | None = None
        self._asked: set[str] = set()
        self._opened: set[str] = set()
        #: Whether the title search has only an old, short answer.
        self._short = False
        #: Why a part of the search did not take place.
        self.missing: Suspend | None = None

    @property
    def exact(self) -> bool:
        return self._result is not None and self._result.status is MatchStatus.EXACT

    @property
    def nothing(self) -> bool:
        return self._result is None or self._result.status is MatchStatus.NOT_FOUND

    def conclude(self, missing: str | None = None) -> MatchResult:
        """``missing`` says why the search did not take place, or not in full."""
        reason = missing or "No Amazon.de product was found."
        return self._result or _not_found(self.listing.listing_id, reason)

    def looks_left(self) -> Look:
        """What could still settle the listing after this."""
        run, before = self._run, self._item
        looks = Look.NONE
        if self.exact:
            return looks
        if self._short:
            looks |= Look.TITLE
        if run._needs_details(self.listing) and (
            before.result is None or Look.PAGE in before.looks
        ):
            looks |= Look.PAGE
            if self._result is not None and self._result.ask_listing:
                looks |= Look.URGENT
        if (
            self.nothing
            and self.listing.image_urls
            and (
                before.result is None
                or before.result.status is not MatchStatus.NOT_FOUND
                or Look.PICTURE in before.looks
            )
        ):
            looks |= Look.PICTURE
        # Those that this run knows how to take, and has not taken yet.
        possible = Look.URGENT
        for site in run._sites:
            possible |= site.look
        return looks & possible & ~run._taken.get(before.row, Look.NONE)

    async def start_with_result(self) -> None:
        """Judge what earlier searches have found, now with all that is known."""
        if (result := self._item.result) is not None:
            stored = (result.candidate, *result.alternatives)
            found = {c.asin: c for c in stored if c is not None}
            # Only a few versions are stored with a result. The page that was read has all.
            read = [asin for asin, c in found.items() if _has_details(c)]
            for version in await self._run._pages_read(read, self._since):
                found.setdefault(version.asin, version)
            await self._judge(list(found.values()))

    async def search_title(self, new: bool = False) -> None:
        """Amazon alone, with what is known about the listing. ``new`` rules out old answers."""
        run = self._run
        await self._ask([partial(run._among_loaded, self.listing, self._since)])
        if not self.exact:
            await self._ask(run._by_code(self.listing, self._since, self._asked))
        if not self.exact and not new:
            older = await run._older_answer(self.listing, self._since)
            if older is not None:
                self._short = True
                await self._judge(older)
        if not self.exact and not self._short:
            await self._ask(run._by_title(self.listing, self._since, self._asked))
        await self._look_closer()
        if self.nothing and not self._short and self.missing is None:
            broadest = run._matcher.queries(self.listing)[-1:]
            await self._ask(run._by_title(self.listing, self._since, self._asked, broadest))
            await self._look_closer()

    async def read_page(self) -> None:
        """The listing's own page, and what to ask Amazon with it."""
        run = self._run
        if not run._needs_details(self.listing):
            return  # it was read before, so the search has used it already
        before = set(run._matcher.queries(self.listing))
        try:
            details = await run._enricher.submit(self.listing)
        except (ProviderUnavailable, InvalidResponse):
            if not self._lenient:
                raise
            return
        if details == self.listing:
            return
        self.listing = details
        if self._candidates:
            self._result = await run._decide(details, list(self._candidates.values()))
        if not self.exact:
            await self._ask(run._by_code(details, self._since, self._asked))
        if self.nothing:
            again = run._another_title(details, before, self._asked, bool(self._candidates))
            await self._ask(run._by_title(details, self._since, self._asked, again))
        await self._look_closer()

    async def search_picture(self) -> None:
        try:
            await self._ask(self._run._image_requests(self.listing, self._since))
        except (ProviderUnavailable, InvalidResponse):
            if not self._lenient or self._run._by_picture_only:
                raise
        await self._look_closer()

    async def _ask(self, requests: Iterable[_Request]) -> None:
        for request in requests:
            try:
                found = await request()
            except Suspend as exc:
                if self.missing is None or exc.until is not None:
                    self.missing = exc
                continue
            await self._judge(found)
            if self.exact:
                return

    async def _judge(self, found: list[Candidate]) -> None:
        if new := _news(self._candidates, found):
            self._candidates.update(new)
            self._result = await self._run._decide(self.listing, list(self._candidates.values()))

    async def _look_closer(self) -> None:
        """Amazon showed the right product, but perhaps in another size, colour or pack.

        Its own page lists them all. That is one page instead of up to three: the listing's
        own page, the search for its code and the picture search.
        """
        while self._result is not None and not self.exact and len(self._opened) < _PRODUCT_PAGES:
            asin = self._result.look_at
            if asin is None or asin in self._opened:
                return
            self._opened.add(asin)
            try:
                await self._ask(self._run._by_product(asin, self._since))
            except InvalidResponse:
                return
            except ProviderUnavailable:
                if not self._lenient:
                    raise
                return  # it has to do without


def _first(errors: ExceptionGroup) -> Exception:
    """The error that ended the run. A request to stop for the user outranks its side effects."""
    suspended = errors.subgroup(Suspend)
    found: Exception = suspended or errors
    while isinstance(found, ExceptionGroup):
        found = found.exceptions[0]
    return found


def _news(known: dict[str, Candidate], found: Iterable[Candidate]) -> dict[str, Candidate]:
    """What an answer adds: new products, details of known ones, and that the picture fits."""
    news: dict[str, Candidate] = {}
    for c in found:
        if (old := known.get(c.asin)) is None:
            news.setdefault(c.asin, c)
        elif _has_details(c) and not _has_details(old):
            # A code that Amazon was only asked for is not one that the page states.
            codes = c if c.gtins or not old.gtins else old
            news[c.asin] = replace(
                c,
                gtins=codes.gtins,
                source=codes.source,
                by_picture=c.by_picture or old.by_picture,
                image_urls=c.image_urls or old.image_urls,
            )
        elif c.by_picture and not old.by_picture:
            news[c.asin] = replace(old, by_picture=True, image_urls=old.image_urls or c.image_urls)
    return news


def _has_details(c: Candidate) -> bool:
    """Whether this is from the product's own page. Results tell only that it has versions."""
    return bool(c.brand or c.attributes.keys() - {VERSIONS})


def _not_found(listing_id: str, detail: str) -> MatchResult:
    evidence = (Evidence("Search", detail=detail),)
    return MatchResult(listing_id, MatchStatus.NOT_FOUND, evidence=evidence)


def _error(listing_id: str, message: str) -> MatchResult:
    return MatchResult(listing_id, MatchStatus.ERROR, error=message)


def _expected_total(partitions: Iterable[Partition]) -> int | None:
    """Size of the store as the provider reports it. Split partitions count via their parts."""
    total, known = 0, False
    for p in partitions:
        if p.status is PartitionStatus.SPLIT:
            continue
        if p.status in (PartitionStatus.COMPLETE, PartitionStatus.TRUNCATED):
            total, known = total + p.retrieved, True
        elif p.expected is not None:
            total, known = total + p.expected, True
    return total if known else None
