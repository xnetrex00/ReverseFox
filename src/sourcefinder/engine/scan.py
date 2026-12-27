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
from collections.abc import Awaitable, Callable, Iterable, Sequence
from concurrent.futures import Executor, ThreadPoolExecutor
from contextlib import AsyncExitStack
from dataclasses import dataclass
from functools import partial
from pathlib import PurePath
from typing import Any

from ..config import AppConfig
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
    ProviderError,
    ProviderUnavailable,
    SellerNotFound,
)
from ..models import (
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
    Source,
    Usage,
    Verdict,
)
from .batcher import Batcher
from .gate import Limit, ProviderGate, Suspend

log = logging.getLogger(__name__)

_DAY = 86400
_FEED = 256
_FLUSH_EVERY = 0.3
_FLUSH_SIZE = 200
_PUBLISH_EVERY = 0.25
#: The time estimate looks back this far.
_RATE_WINDOW = 120.0


type _Request = Callable[[], Awaitable[list[Candidate]]]
type _Consider = Callable[[Sequence[Candidate]], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class Outcome:
    state: ScanState
    message: str = ""
    issue: Issue | None = None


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
    ) -> None:
        self._store = store
        self._scan = store.scan(scan_id)
        self._config = config
        self._matcher = matcher
        #: "Not found" says something only about the providers that were asked.
        self._version = "+".join([matcher.version, *sorted(p.name for p in candidate_providers)])
        self._publish = publish

        self._running = asyncio.Event()
        self._running.set()
        self._source_gate = self._gate(listing_provider)
        self._listings = listing_provider
        self._gates = [self._gate(p) for p in candidate_providers]
        self._all_gates: list[ProviderGate[Any]] = [self._source_gate, *self._gates]
        self._disabled: dict[str, str] = {}

        #: SQLite and GPU work each get one thread; reads for progress must not wait for writes.
        self._writer = ThreadPoolExecutor(1, "db-writer")
        self._reader = ThreadPoolExecutor(1, "db-reader")
        self._match_thread = ThreadPoolExecutor(1, "matcher")

        self._enricher = Batcher(
            self._enrich_batch,
            listing_provider.enrich_batch_size,
            delay=0.1,
            parallel=config.ebay.concurrency,
        )
        self._code_lookups = {
            gate.name: Batcher(
                partial(self._identifier_batch, gate),
                gate.provider.identifier_batch_size,
                delay=0.15,
                parallel=config.keepa.concurrency,
            )
            for gate in self._with(CAP_IDENTIFIER)
        }
        self._decider = Batcher(
            self._match_batch, max(16, config.matching.image_batch_size), delay=0.02, parallel=1
        )

        self._discovery_done = self._scan.discovery_done
        self._discovery_error: ProviderError | None = None
        self._new_listings = asyncio.Event()
        self._pages = 0
        self._finished: list[FinishedListing] = []
        self._finished_total = 0
        self._processed_total = 0
        self._samples: deque[tuple[float, int]] = deque()
        self._expected: int | None = None

    # ----------------------------------------------------------------- setup

    def _gate[P: ListingProvider | CandidateProvider](self, provider: P) -> ProviderGate[P]:
        config, scan = self._config, self._scan
        limit: Limit | None = None
        concurrency = config.keepa.concurrency
        if scan.source is not Source.DEMO:
            if provider.name == "ebay":
                concurrency = config.ebay.concurrency
                used = self._store.usage_today().get(provider.name)
                limit = Limit(
                    "requests",
                    "day",
                    config.ebay.daily_request_limit,
                    used.requests if used else 0,
                )
            elif provider.name == "keepa":
                used = self._store.usage_of_scan(scan.id, provider.name)
                limit = Limit("tokens", "scan", config.keepa.tokens_per_scan_limit, used.tokens)
            elif CAP_IMAGE in getattr(provider, "capabilities", ()):
                used = self._store.usage_of_scan(scan.id, provider.name)
                limit = Limit(
                    "requests", "scan", config.visual.searches_per_scan_limit, used.requests
                )
        return ProviderGate(
            provider,
            self._running,
            concurrency=concurrency,
            max_attempts=config.engine.max_attempts,
            limit=limit,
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
        self._samples.clear()

    def resume(self) -> None:
        self._running.set()

    def live_usage(self) -> list[Usage]:
        return [gate.provider.usage() for gate in self._all_gates]

    async def run(self) -> Outcome:
        """Work until the scan is complete, suspended or cancelled."""
        helpers = [
            asyncio.create_task(self._flush_loop()),
            asyncio.create_task(self._publish_loop()),
        ]
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self._discover())
                group.create_task(self._work())
            return await self._conclude()
        except ExceptionGroup as errors:
            cause = _first(errors)
            if not isinstance(cause, Suspend):
                raise cause from None
            return Outcome(ScanState.PAUSED, str(cause), cause.issue)
        finally:
            for task in helpers:
                task.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)
            await self._close()

    async def _conclude(self) -> Outcome:
        await self._flush()
        if self._discovery_error is not None:
            issue = (
                Issue.INVALID_STORE
                if isinstance(self._discovery_error, SellerNotFound)
                else Issue.UNKNOWN
            )
            return Outcome(ScanState.FAILED, str(self._discovery_error), issue)
        counts = await self._in(self._reader, self._store.counts, [self.scan_id])
        notes = list(self._disabled.values())
        if not counts.discovered:
            notes.append("No active fixed-price listings were found in this store.")
        if not self._store.scan(self.scan_id).coverage_complete:
            notes.append("A provider limit kept part of the store out of reach.")
        if counts.errors:
            notes.append(f"{counts.errors:,} products failed. Use Retry Failed to try them again.")
        return Outcome(ScanState.COMPLETED, " ".join(notes))

    async def _close(self) -> None:
        batchers: list[Batcher[Any, Any]] = [
            self._enricher,
            self._decider,
            *self._code_lookups.values(),
        ]
        await asyncio.gather(*(b.aclose() for b in batchers))
        await self._flush()
        for gate in self._all_gates:
            try:
                await gate.provider.aclose()
            except Exception:
                log.exception("Closing %s failed", gate.name)
        for executor in (self._match_thread, self._reader, self._writer):
            await asyncio.to_thread(executor.shutdown)

    # ----------------------------------------------------------------- discovery

    async def _discover(self) -> None:
        if self._discovery_done:
            return
        try:
            seller = self._scan.seller_ref
            if seller is None:
                seller = await self._source_gate.call(
                    partial(self._listings.resolve_seller, self._scan.input_text)
                )
                label = PurePath(seller).name if self._scan.source is Source.CSV else seller
                await self._in(
                    self._writer,
                    partial(self._store.update_scan, self.scan_id, seller_ref=seller, label=label),
                )
            await self._read_store(seller)
        except ProviderError as exc:
            log.warning("Discovery ended early: %s", exc)
            self._discovery_error = exc
        partitions = await self._in(self._reader, self._store.partitions, self.scan_id)
        complete = bool(partitions) and all(
            p.status in (PartitionStatus.COMPLETE, PartitionStatus.SPLIT) for p in partitions
        )
        done = self._discovery_error is None
        await self._in(
            self._writer,
            partial(
                self._store.update_scan,
                self.scan_id,
                discovery_done=done,
                coverage_complete=complete,
            ),
        )
        self._discovery_done = True
        self._new_listings.set()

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
        pages = self._listings.discover(seller, list(known.values()))
        async with AsyncExitStack() as cleanup:
            if (close := getattr(pages, "aclose", None)) is not None:
                cleanup.push_async_callback(close)
            async for listings, partition in pages:
                await self._in(
                    self._writer, self._store.save_page, self.scan_id, listings, partition, max_age
                )
                known[partition.key] = partition
                self._expected = _expected_total(known.values())
                self._pages += 1
                self._source_gate.succeeded()
                self._new_listings.set()
                await self._source_gate.ready()

    # ----------------------------------------------------------------- work

    async def _work(self) -> None:
        """Feed unprocessed listings to a bounded number of workers."""
        slots = asyncio.Semaphore(self._config.engine.listing_concurrency)
        last_row = 0
        async with asyncio.TaskGroup() as workers:
            active: set[asyncio.Task[None]] = set()
            while True:
                discovery_done = self._discovery_done
                self._new_listings.clear()
                items = await self._in(
                    self._reader, self._store.pending, self.scan_id, last_row, _FEED
                )
                if not items:
                    if not discovery_done:
                        await self._new_listings.wait()
                        continue
                    if active:
                        await asyncio.wait(active)
                    await self._flush()
                    # Listings queued again during the scan lie behind ``last_row``.
                    if not await self._in(self._reader, self._store.pending, self.scan_id, 0, 1):
                        return
                    last_row = 0
                    continue
                last_row = items[-1].row
                reused = await self._reusable(items)
                for item in items:
                    await self._running.wait()
                    if (earlier := reused.get(item.row)) is not None:
                        self._finish(earlier, processed=False)
                        continue
                    await slots.acquire()
                    task = workers.create_task(self._process(item))
                    active.add(task)
                    task.add_done_callback(active.discard)
                    task.add_done_callback(lambda _: slots.release())

    async def _reusable(self, items: list[PendingListing]) -> dict[int, FinishedListing]:
        engine, now = self._config.engine, time.time()
        return await self._in(
            self._reader,
            self._store.reusable,
            items,
            self._scan.source,
            self._version,
            now - engine.reuse_match_days * _DAY,
            now - engine.reuse_no_match_days * _DAY,
        )

    async def _process(self, item: PendingListing) -> None:
        listing = item.listing
        try:
            if not listing.enriched:
                listing = await self._enricher.submit(listing)
            result = await self._find(listing)
        except ProviderError as exc:
            result = _error(item.listing.listing_id, str(exc))
        except Suspend:
            raise
        except Exception as exc:
            log.exception("Listing %s failed", item.listing.listing_id)
            result = _error(item.listing.listing_id, f"Unexpected error: {type(exc).__name__}")
        self._finish(
            FinishedListing(
                row=item.row,
                listing_id=item.listing.listing_id,
                fingerprint=item.fingerprint,
                result=result,
                listing=listing if listing is not item.listing else None,
            )
        )

    async def _find(self, listing: Listing) -> MatchResult:
        """The search cascade, cheapest step first. Stops at the first exact match."""
        candidates: dict[str, Candidate] = {}
        result: MatchResult | None = None

        async def consider(found: Sequence[Candidate]) -> bool:
            nonlocal result
            new = {c.asin: c for c in found if c.asin not in candidates}
            if new:
                candidates.update(new)
                result = await self._decide(listing, list(candidates.values()))
            return result is not None and result.status is MatchStatus.EXACT

        if codes := self._matcher.identifiers(listing):
            for gate in self._with(CAP_IDENTIFIER):
                lookup = self._code_lookups[gate.name]
                found = await asyncio.gather(*(lookup.submit(code) for code in codes))
                if await consider([c for part in found for c in part]):
                    break
        if result is None or result.status is not MatchStatus.EXACT:
            await self._search_keywords(listing, consider)
        if result is None or result.status is MatchStatus.NOT_FOUND:
            await self._search_image(listing, consider)
        return result or MatchResult(
            listing.listing_id,
            MatchStatus.NOT_FOUND,
            evidence=(Evidence("Search", detail="No Amazon.de product was found."),),
        )

    async def _search_keywords(self, listing: Listing, consider: _Consider) -> None:
        limit = self._config.engine.max_candidates
        queries = self._matcher.queries(listing)[: self._config.engine.max_keyword_queries]
        for query in queries:
            for gate in self._with(CAP_KEYWORD):
                request = partial(gate.provider.by_keywords, query, limit)
                found = await self._cached(gate, "keyword", f"{limit}:{query}", request)
                if await consider(found):
                    return

    async def _search_image(self, listing: Listing, consider: _Consider) -> None:
        if not listing.image_urls or not self._config.visual.enabled:
            return
        url = listing.image_urls[0]
        for gate in self._with(CAP_IMAGE):
            if gate.name in self._disabled:
                continue
            try:
                found = await self._cached(gate, "image", url, partial(gate.provider.by_image, url))
            except Suspend as exc:
                # The scan is complete without this optional step, so it goes on.
                self._disabled[gate.name] = f"Visual search was turned off: {exc}"
                continue
            if await consider(found):
                return

    async def _decide(self, listing: Listing, candidates: list[Candidate]) -> MatchResult:
        plausible = self._matcher.prefilter(listing, candidates)
        if not plausible:
            return MatchResult(
                listing.listing_id,
                MatchStatus.NOT_FOUND,
                evidence=(
                    Evidence(
                        "Search",
                        verdict=Verdict.CONFLICT,
                        detail=f"None of {len(candidates)} products found fits this listing.",
                    ),
                ),
            )
        prepared = await self._matcher.prepare(listing, plausible)
        return await self._decider.submit(MatchJob(listing, tuple(plausible), prepared))

    # ----------------------------------------------------------------- batched steps

    async def _enrich_batch(self, listings: list[Listing]) -> list[Listing]:
        return await self._source_gate.call(partial(self._listings.enrich, listings))

    async def _identifier_batch(
        self, gate: ProviderGate[CandidateProvider], codes: list[str]
    ) -> list[list[Candidate]]:
        unique = list(dict.fromkeys(codes))
        found = await self._in(
            self._reader, self._store.cached_candidates, gate.name, "code", unique
        )
        if missing := [c for c in unique if c not in found]:
            answer = await gate.call(partial(gate.provider.by_identifiers, missing))
            by_code: dict[str, list[Candidate]] = {code: [] for code in missing}
            for candidate in answer:
                for code in {normalize_gtin(g) for g in candidate.gtins}:
                    if code in by_code:
                        by_code[code].append(candidate)
            await self._remember(gate, "code", by_code)
            found.update(by_code)
        return [found[code] for code in codes]

    async def _cached(
        self, gate: ProviderGate[CandidateProvider], kind: str, key: str, request: _Request
    ) -> list[Candidate]:
        found = await self._in(self._reader, self._store.cached_candidates, gate.name, kind, [key])
        if key not in found:
            found = {key: await gate.call(request)}
            await self._remember(gate, kind, found)
        return found[key]

    async def _remember(
        self, gate: ProviderGate[CandidateProvider], kind: str, found: dict[str, list[Candidate]]
    ) -> None:
        policy, engine = gate.provider.policy(), self._config.engine
        if not policy.may_persist:
            return
        max_age = engine.reuse_match_days * _DAY
        if policy.max_age_seconds is not None:
            max_age = min(max_age, policy.max_age_seconds)
        await self._in(
            self._writer,
            self._store.save_candidates,
            gate.name,
            kind,
            found,
            max_age,
            engine.reuse_no_match_days * _DAY,
        )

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

    def _finish(self, item: FinishedListing, processed: bool = True) -> None:
        self._finished.append(item)
        self._finished_total += 1
        self._processed_total += processed

    async def _flush(self) -> None:
        while self._finished:
            batch, self._finished = self._finished[:_FLUSH_SIZE], self._finished[_FLUSH_SIZE:]
            await self._in(
                self._writer, self._store.save_results, self.scan_id, batch, self._version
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
        while True:
            started = time.monotonic()
            self._publish(await self.progress())
            # Counting takes longer in very large stores: never spend more than a tenth on it.
            await asyncio.sleep(max(_PUBLISH_EVERY, 10 * (time.monotonic() - started)))

    async def progress(self) -> ScanProgress:
        counts = await self._in(self._reader, self._store.counts, [self.scan_id])
        scan = await self._in(self._reader, self._store.scan, self.scan_id)
        state, issue, message = ScanState.RUNNING, None, ""
        if not self._running.is_set():
            state = ScanState.PAUSED
        else:
            for gate in self._all_gates:
                if (wait := gate.waiting()) is not None:
                    state, (issue, message) = ScanState.WAITING, wait
                    break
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
            unique_links=counts.unique_links,
            eta_seconds=self._eta(counts),
            discovery_done=scan.discovery_done,
            coverage_complete=scan.coverage_complete,
            message=message,
            issue=issue,
        )

    def _eta(self, counts: Counts) -> float | None:
        """Remaining time from the measured pace, or from the token refill if that is slower."""
        now = time.monotonic()
        if not self._running.is_set():
            return None
        self._samples.append((now, self._finished_total))
        while now - self._samples[0][0] > _RATE_WINDOW:
            self._samples.popleft()
        since, finished_then = self._samples[0]
        finished = self._finished_total - finished_then
        total = counts.discovered
        if not self._discovery_done:
            if self._expected is None:
                return None
            total = max(total, self._expected)
        remaining = max(0, total - counts.scanned)
        if finished < 10 or now - since < 3:
            return None
        eta = remaining * (now - since) / finished
        limits = [g.seconds_needed(remaining, self._processed_total) for g in self._gates]
        return max([eta, *(x for x in limits if x is not None)])


def _first(errors: ExceptionGroup) -> Exception:
    """The error that ended the run. A request to stop for the user outranks its side effects."""
    suspended = errors.subgroup(Suspend)
    found: Exception = suspended or errors
    while isinstance(found, ExceptionGroup):
        found = found.exceptions[0]
    return found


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
