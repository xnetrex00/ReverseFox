"""One scan: discover a store, process its listings, keep every step on disk.

The database is the work queue. Discovery writes pages into it, workers read unprocessed
listings from it, and a listing counts as done only when its result is stored. Closing the app
or losing power therefore costs at most the listings that were in flight.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from concurrent.futures import Executor, ThreadPoolExecutor
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from functools import partial
from typing import Any
from weakref import WeakValueDictionary

from ..config import AppConfig
from ..db.codec import picture_key
from ..db.reuse import Reuse, rules_of
from ..db.store import Counts, FinishedListing, PendingListing, Store
from ..identifiers import normalize_gtin
from ..interfaces import (
    CAP_IDENTIFIER,
    CAP_IMAGE,
    CAP_KEYWORD,
    CandidateProvider,
    InvalidResponse,
    ListingProvider,
    Matcher,
    PageFailed,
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
#: Products that wait for the picture search, at most. It is the slowest site by far, so they
#: do not hold up the text search of the others.
_PICTURE_QUEUE = 2000
#: A page can take half a minute, plus its place in the provider's queue. After this it hangs.
_CALL_TIMEOUT = 300.0
#: With the growing pauses after a block, this spans more than half a day.
_MAX_FRUITLESS = 8
#: A page of the store's list stands for up to 240 products. If it fails, it gets this many more
#: tries, with pauses of one minute, two minutes and so on.
_LIST_TRIES, _LIST_PAUSE = 5, 60.0
#: How often the log says how far the scan is.
_REPORT_EVERY = 300.0
#: So long the browser stays open for the user to answer a site's question, before the next
#: store gets it.
_PATIENCE = 300.0

_CAPABILITIES = {
    SearchMode.CASCADE: {CAP_IDENTIFIER, CAP_KEYWORD, CAP_IMAGE},
    SearchMode.IMAGE: {CAP_IMAGE},
}


type _Request = Callable[[], Awaitable[list[Candidate]]]


class _Slot:
    """A listing's place among those being searched. Given back once, early or at the end."""

    def __init__(self, slots: asyncio.Semaphore) -> None:
        self._slots: asyncio.Semaphore | None = slots

    def release(self, _task: object = None) -> None:
        slots, self._slots = self._slots, None
        if slots is not None:
            slots.release()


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


class _StepAside(Exception):
    """Only a blocked search site is missing here, and another store has work to do."""

    def __init__(self, block: Suspend) -> None:
        super().__init__(str(block))
        self.until = block.until or 0.0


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

        #: SQLite and GPU work each get one thread; reads for progress must not wait for writes.
        self._writer = ThreadPoolExecutor(1, "db-writer")
        self._reader = ThreadPoolExecutor(1, "db-reader")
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
        #: Listings whose text search is over, and those of them that went on to pictures.
        self._text_done = self._to_pictures = 0
        self._picture_queue = asyncio.Semaphore(_PICTURE_QUEUE)
        self._expected: int | None = None
        self._active: set[asyncio.Task[None]] = set()
        #: Whether listings were put back because of trouble that passes.
        self._deferred = False
        #: Listings whose page failed once. They get another try at the end, but only one.
        self._failed_once: set[int] = set()
        #: Rounds in a row that got nowhere.
        self._fruitless = 0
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
        return Reuse(
            source=self._scan.source,
            rules=rules_of(self._matcher.version, self._config.matching),
            search="+".join(asked),
            no_match_after=time.time() - self._config.engine.reuse_no_match_days * _DAY,
        )

    def _with(self, capability: str) -> list[ProviderGate[CandidateProvider]]:
        return [g for g in self._gates if capability in g.provider.capabilities]

    async def _in[T](self, executor: Executor, work: Callable[..., T], *args: object) -> T:
        return await asyncio.get_running_loop().run_in_executor(executor, work, *args)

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
            await self._in(self._writer, self._store.requeue, self.scan_id, False)
            async with asyncio.TaskGroup() as group:
                group.create_task(self._discover())
                group.create_task(self._work())
            return await self._conclude()
        except ExceptionGroup as errors:
            cause = _first(errors)
            if isinstance(cause, _StepAside):
                return Outcome(ScanState.QUEUED, str(cause), Issue.BLOCKED, cause.until)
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
                await gate.notice_answer()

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
        return Outcome(ScanState.COMPLETED, " ".join(notes), reason.issue if reason else None)

    def _search_off(self) -> Suspend:
        """Why listings were left unsearched."""
        for gate in self._gates:
            if gate.suspended is not None:
                return gate.suspended
        return Suspend(Issue.NOT_CONFIGURED, "No search is turned on for this mode.", None)

    async def _close(self) -> None:
        batchers: list[Batcher[Any, Any]] = [
            self._enricher,
            self._decider,
            *self._code_lookups.values(),
        ]
        await asyncio.gather(*(b.aclose() for b in batchers))
        await self._flush()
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
        for executor in (self._match_thread, self._reader, self._writer):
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
            except PageFailed as exc:
                failures = failures + 1 if self._pages == pages else 1
                pages = self._pages
                if failures <= _LIST_TRIES:
                    log.info("The store's list is tried again in %d min", failures)
                    await asyncio.sleep(_LIST_PAUSE * failures)
                    continue
                self._discovery_error = exc
            except ProviderError as exc:
                log.warning("Discovery ended early: %s", exc)
                self._discovery_error = exc
            break
        partitions = await self._in(self._reader, self._store.partitions, self.scan_id)
        await self._in(
            self._writer,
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
            await self._in(
                self._writer, partial(self._store.update_scan, self.scan_id, seller_ref=seller)
            )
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
                await self._in(
                    self._writer,
                    self._store.save_page,
                    self.scan_id,
                    listings,
                    partition,
                    max_age,
                    reuse,
                )
                if not known.keys() - {partition.key} and listings and listings[0].seller:
                    label = listings[0].seller
                    await self._in(
                        self._writer, partial(self._store.update_scan, self.scan_id, label=label)
                    )
                known[partition.key] = partition
                self._expected = _expected_total(known.values())
                self._pages += 1
                self._source_gate.succeeded()
                self._new_listings.set()
                await self._source_gate.ready()

    # ----------------------------------------------------------------- work

    async def _work(self) -> None:
        """Feed unprocessed listings to a bounded number of workers.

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
                        return
                    else:
                        last_row, due = 0, False
                    continue
                last_row = items[-1].row
                for item in items:
                    await self._running.wait()
                    await self._search_possible()
                    await slots.acquire()
                    slot = _Slot(slots)
                    task = workers.create_task(self._process(item, slot))
                    self._active.add(task)
                    task.add_done_callback(self._active.discard)
                    task.add_done_callback(slot.release)

    async def _another_round(self) -> bool:
        """At the end of the queue: whether listings that were put back can be tried again."""
        await self._flush()
        if self._deferred:
            self._fruitless = (
                0 if self._searched_total > self._searched_before else (self._fruitless + 1)
            )
            self._searched_before = self._searched_total
            away = [g for g in self._all_gates if g.suspended_for_now]
            # A site that has refused every store so far does not get as many tries from each.
            hopeless = bool(away) and all(g.blocks > _MAX_FRUITLESS for g in away)
            if self._fruitless < _MAX_FRUITLESS and not hopeless:
                await self._back(away)
                self._deferred = False
                await self._in(self._writer, self._store.requeue, self.scan_id, False)
        # ``retry_failed`` may have queued listings during the scan as well.
        return bool(await self._in(self._reader, self._store.pending, self.scan_id, 0, 1))

    async def _search_possible(self) -> None:
        """Hold the listings back while every search site is out of reach."""
        since = time.monotonic()
        while self._gates and all(g.suspended_for_now for g in self._gates):
            await self._step_aside(self._gates, since)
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
            await self._in(self._writer, self._store.requeue, self.scan_id, False)
        raise _StepAside(min(away, key=lambda s: s.until or 0.0))

    def _needs_details(self, listing: Listing) -> bool:
        return not listing.enriched and self._scan.mode is SearchMode.CASCADE

    def _details_first(self, listing: Listing) -> bool:
        """Whether title and picture cannot say which of several versions is sold."""
        several = listing.variation_id is not None or VERSIONS in listing.attributes
        return several and self._needs_details(listing)

    def _oldest_answer(self, item: PendingListing) -> float:
        """An answer from the cache counts for this listing if it was given after this time."""
        if self._scan.full:
            return self._scan.created_at.timestamp()
        # A known listing needs another decision, not another search.
        return 0.0 if item.known else self._reuse.no_match_after

    async def _process(self, item: PendingListing, slot: _Slot) -> None:
        listing, searched = item.listing, True
        try:
            if self._details_first(listing):
                listing = await self._enricher.submit(listing)
            listing, result, searched = await self._find(item, listing, slot)
        except PageFailed as exc:
            if item.row in self._failed_once:
                result = _error(item.listing.listing_id, str(exc))
            else:  # the others go first, and it gets another try at the end
                self._failed_once.add(item.row)
                self._deferred, searched = True, False
                result = _not_found(item.listing.listing_id, str(exc))
        except ProviderError as exc:
            result = _error(item.listing.listing_id, str(exc))
        except Suspend as exc:
            if exc.until is None:
                raise
            self._deferred, searched = True, False
            result = _not_found(item.listing.listing_id, str(exc))
        except Exception as exc:
            log.exception("Listing %s failed", item.listing.listing_id)
            result = _error(item.listing.listing_id, f"Unexpected error: {type(exc).__name__}")
        self._save(item, listing, result, searched)

    def _save(
        self, item: PendingListing, listing: Listing, result: MatchResult, searched: bool
    ) -> None:
        self._finish(
            FinishedListing(
                row=item.row,
                listing_id=item.listing.listing_id,
                fingerprint=item.fingerprint,
                result=result,
                listing=listing if listing is not item.listing else None,
                searched=searched,
            )
        )

    async def _find(
        self, item: PendingListing, listing: Listing, slot: _Slot
    ) -> tuple[Listing, MatchResult, bool]:
        """The search cascade, cheapest step first. Stops at the first exact match.

        Title and picture from the shop's list often suffice. The listing's own page is opened
        only if they do not. The picture search comes last and does not hold up other listings.

        Returns the listing with what was learned about it, and whether the search took place. A
        search service that is out of quota does not end the scan: the listing stays open for the
        user, or for a later retry.
        """
        since = self._oldest_answer(item)
        candidates: dict[str, Candidate] = {}
        result: MatchResult | None = None
        searched = bool(self._gates)
        asked: set[str] = set()

        def is_exact() -> bool:
            return result is not None and result.status is MatchStatus.EXACT

        def is_open() -> bool:
            return result is None or result.status is MatchStatus.NOT_FOUND

        def postpone(reason: Suspend) -> None:
            nonlocal searched
            searched = False
            self._deferred |= reason.until is not None

        async def search(requests: Iterable[_Request]) -> None:
            nonlocal result
            for request in requests:
                try:
                    found = await request()
                except Suspend as exc:
                    postpone(exc)
                    continue
                if new := _news(candidates, found):
                    candidates.update(new)
                    result = await self._decide(listing, list(candidates.values()))
                if is_exact():
                    return

        if self._scan.mode is SearchMode.CASCADE:
            await search(self._by_code(listing, since, asked))
            if not is_exact():
                await search(self._by_title(listing, since, asked))
            # If the title could not be searched, nobody knows yet whether the page is needed.
            if not is_exact() and searched and self._needs_details(listing):
                try:
                    details = await self._enricher.submit(listing)
                except Suspend as exc:
                    if exc.until is None:
                        raise
                    postpone(exc)
                    details = listing
                except ProviderUnavailable as exc:
                    if isinstance(exc, PageFailed) and item.row not in self._failed_once:
                        raise
                    details = listing  # it has to do without
                if details != listing:
                    before = set(self._matcher.queries(listing))
                    listing = details
                    if candidates:
                        result = await self._decide(listing, list(candidates.values()))
                    if not is_exact():
                        await search(self._by_code(listing, since, asked))
                    if is_open():
                        again = self._another_title(listing, before, asked, bool(candidates))
                        await search(self._by_title(listing, since, asked, again))
        self._text_done += 1

        if is_open() and (requests := list(self._image_requests(listing, since))):
            self._to_pictures += 1
            if self._scan.mode is SearchMode.CASCADE:
                async with self._picture_queue:
                    slot.release()
                    # The details are kept even if the app closes before its turn comes.
                    waiting = result or _not_found(listing.listing_id, "Waits for its turn.")
                    self._save(item, listing, waiting, False)
                    await search(requests)
            else:
                await search(requests)

        if result is None:
            reason = "No Amazon.de product was found." if searched else str(self._search_off())
            result = _not_found(listing.listing_id, reason)
        return listing, result, searched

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

    def _by_title(
        self, listing: Listing, since: float, asked: set[str], queries: list[str] | None = None
    ) -> Iterator[_Request]:
        engine = self._config.engine
        limit = engine.max_candidates
        if queries is None:
            queries = self._matcher.queries(listing)[: engine.max_keyword_queries]
        for query in [q for q in queries if q not in asked]:
            asked.add(query)
            for gate in self._with(CAP_KEYWORD):
                request = partial(gate.provider.by_keywords, query, limit)
                yield partial(self._cached, gate, "keyword", f"{limit}:{query}", since, request)

    def _image_requests(self, listing: Listing, since: float) -> Iterator[_Request]:
        for url in listing.image_urls[:1]:
            for gate in self._with(CAP_IMAGE):
                request = partial(gate.provider.by_image, url)
                yield partial(self._cached, gate, "image", picture_key(url), since, request)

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
    ) -> list[Candidate]:
        async def ask() -> list[Candidate]:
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
        await self._in(self._writer, self._store.save_candidates, gate.name, kind, found, max_age)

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
            await self._in(
                self._writer, self._store.save_results, self.scan_id, batch, self._reuse.version
            )
        for gate in self._all_gates:
            requests, tokens = gate.unrecorded_usage()
            if requests or tokens:
                await self._in(
                    self._writer, self._store.add_usage, gate.name, self.scan_id, requests, tokens
                )

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(_FLUSH_EVERY)
            await self._flush()

    async def _publish_loop(self) -> None:
        reported = -_REPORT_EVERY
        while True:
            started = time.monotonic()
            self._publish(progress := await self.progress())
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
            " %d in work, %d went on to pictures; requests: %s",
            p.scan_id,
            p.state,
            p.scanned,
            p.discovered,
            p.matches,
            p.review,
            p.errors,
            p.unsearched,
            len(self._active),
            self._to_pictures,
            pages,
        )

    async def progress(self) -> ScanProgress:
        counts = await self._in(self._reader, self._store.counts, [self.scan_id])
        scan = await self._in(self._reader, self._store.scan, self.scan_id)
        state, trouble = ScanState.RUNNING, None
        if not self._running.is_set():
            state = ScanState.PAUSED
        else:
            self._measure()
            source = self._source_gate.trouble()
            search = [gate.trouble() for gate in self._gates]
            trouble = next(filter(None, [source, *search]), None)
            reading = not self._discovery_done and source is None
            if trouble and not reading and (not self._active or (search and all(search))):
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
            message=trouble.message if trouble else "",
            issue=trouble.issue if trouble else None,
            resumes_at=trouble.resumes_at if trouble else None,
            reused=counts.reused,
            new_links=counts.new_links,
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
        if self._text_done < 10:
            return None
        longest = 0.0
        for gate in self._all_gates:
            used = gate.provider.usage().requests - self._used_before[gate.name]
            if CAP_IMAGE in getattr(gate.provider, "capabilities", ()):
                share = self._to_pictures / self._text_done
                pages = share * to_start + counts.unsearched
            else:
                reading = self._pages if gate is self._source_gate else 0
                pages = max(0, used - reading) / self._text_done * to_start
            pace = self._paces[gate.name].seconds
            if pages < 1:
                continue
            if pace is None:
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


def _first(errors: ExceptionGroup) -> Exception:
    """The error that ended the run. A request to stop for the user outranks its side effects."""
    suspended = errors.subgroup(Suspend)
    found: Exception = suspended or errors
    while isinstance(found, ExceptionGroup):
        found = found.exceptions[0]
    return found


def _news(known: dict[str, Candidate], found: Iterable[Candidate]) -> dict[str, Candidate]:
    """What an answer adds: new products, and known ones that the picture has confirmed."""
    news: dict[str, Candidate] = {}
    for c in found:
        if (old := known.get(c.asin)) is None:
            news.setdefault(c.asin, c)
        elif c.by_picture and not old.by_picture:
            news[c.asin] = replace(old, by_picture=True, image_urls=old.image_urls or c.image_urls)
    return news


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
