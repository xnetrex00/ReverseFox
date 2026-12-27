"""Scripted providers and a matcher that trusts titles, to test the engine on its own."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path

from sourcefinder.config import AppConfig
from sourcefinder.db import Store
from sourcefinder.engine import Components, Controller
from sourcefinder.interfaces import CAP_IDENTIFIER, CAP_IMAGE, CAP_KEYWORD
from sourcefinder.models import (
    Candidate,
    DataPolicy,
    Listing,
    MatchJob,
    MatchResult,
    MatchStatus,
    Partition,
    PartitionStatus,
    ScanProgress,
    ScanState,
    Usage,
)

type Hook = Callable[[str], Exception | None]


def asin(number: int) -> str:
    return f"B{number:09d}"


def make_listing(number: int, **fields: object) -> Listing:
    return Listing(f"id-{number}", "shop", f"Product {number}", **fields)  # type: ignore[arg-type]


class Script:
    """Decides per call whether it fails, and counts calls."""

    def __init__(self, hook: Hook | None = None, delay: float = 0.0) -> None:
        self.hook, self.delay = hook, delay
        self.calls: list[str] = []
        self.running = self.most_running = 0
        #: Later calls than this one hang until ``release``, so that a test can act in the middle
        #: of a scan without racing against it. Short delays do not help: timers are due up to
        #: 16 ms early on Windows. For the same reason a shorter wait would spin there.
        self.hold_after: int | None = None

    def release(self) -> None:
        self.hold_after = None

    async def step(self, what: str) -> None:
        self.calls.append(what)
        number = len(self.calls)
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        try:
            await asyncio.sleep(self.delay)
            while self.hold_after is not None and number > self.hold_after:
                await asyncio.sleep(0.05)
            if self.hook and (error := self.hook(what)):
                raise error
        finally:
            self.running -= 1


class FakeStore(Script):
    name = "store"
    concurrency = 4
    enrich_batch_size = 5

    def __init__(self, listings: Sequence[Listing], page: int = 10, **options: object) -> None:
        super().__init__(**options)  # type: ignore[arg-type]
        self.listings, self.page = list(listings), page

    async def resolve_seller(self, text: str) -> str:
        await self.step("resolve")
        return text

    async def discover(
        self, seller: str, resume: Sequence[Partition] = ()
    ) -> AsyncIterator[tuple[list[Listing], Partition]]:
        done = {p.key: p for p in resume}
        start = int(done["all"].cursor or 0) if "all" in done else 0
        while True:
            await self.step(f"page:{start}")
            part = self.listings[start : start + self.page]
            start += len(part)
            last = start >= len(self.listings)
            status = PartitionStatus.COMPLETE if last else PartitionStatus.PENDING
            yield part, Partition("all", status, len(self.listings), start, str(start))
            if last:
                return

    async def enrich(self, listings: Sequence[Listing]) -> list[Listing]:
        await self.step(f"enrich:{len(listings)}")
        return list(listings)

    def usage(self) -> Usage:
        return Usage(self.name, len(self.calls))

    def policy(self) -> DataPolicy:
        return DataPolicy()

    async def aclose(self) -> None:
        self.calls.append("closed")


class FakeAmazon(Script):
    """Knows ``Product <n>`` for every n below ``known`` as ASIN n."""

    name = "amazon"
    concurrency = 4
    identifier_batch_size = 10

    def __init__(
        self,
        known: int = 10**9,
        capabilities: Sequence[str] = (CAP_KEYWORD,),
        max_age: int | None = None,
        hold_after: int | None = None,
        **options: object,
    ) -> None:
        super().__init__(**options)  # type: ignore[arg-type]
        self.known, self.capabilities = known, frozenset(capabilities)
        self.max_age, self.hold_after = max_age, hold_after

    def _find(self, number: int) -> list[Candidate]:
        return [Candidate(asin(number), f"Product {number}")] if number < self.known else []

    async def by_identifiers(self, codes: Sequence[str]) -> list[Candidate]:
        await self.step(f"{CAP_IDENTIFIER}:{len(codes)}")
        # The number is the GTIN without its check digit; answered in another notation.
        return [
            Candidate(c.asin, c.title, gtins=(code[1:],))
            for code in codes
            for c in self._find(int(code[:-1]))
        ]

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]:
        await self.step(f"{CAP_KEYWORD}:{query}")
        return self._find(int(query.split()[-1]))

    async def by_image(self, image_url: str) -> list[Candidate]:
        await self.step(f"{CAP_IMAGE}:{image_url}")
        return [Candidate(asin(int(image_url)), f"Product {image_url}")]

    def usage(self) -> Usage:
        return Usage(self.name, len(self.calls))

    def policy(self) -> DataPolicy:
        return DataPolicy(max_age_seconds=self.max_age)

    async def aclose(self) -> None:
        self.closed = True


class FakeMatcher:
    """Exact if a candidate has the listing's title."""

    version = "fake"

    def __init__(self, fail: Callable[[Sequence[MatchJob]], None] | None = None) -> None:
        self.fail = fail
        self.batches: list[int] = []
        self.threads: set[str] = set()
        self.closed = False

    def identifiers(self, listing: Listing) -> list[str]:
        return list(listing.gtins)

    def queries(self, listing: Listing) -> list[str]:
        return [listing.title, f"other {listing.title}"]

    async def prepare(self, listing: Listing, candidates: Sequence[Candidate]) -> object:
        return "prepared"

    def match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
        self.batches.append(len(jobs))
        self.threads.add(threading.current_thread().name)
        if self.fail:
            self.fail(jobs)
        results = []
        for job in jobs:
            assert job.prepared == "prepared"
            same = next((c for c in job.candidates if c.title == job.listing.title), None)
            status = MatchStatus.EXACT if same else MatchStatus.NOT_FOUND
            results.append(MatchResult(job.listing.listing_id, status, 99.0, same))
        return results

    def close(self) -> None:
        self.closed = True


class Rig:
    """A controller on fakes, plus a way to wait for what it does."""

    def __init__(
        self,
        store: Store,
        shop: FakeStore,
        amazon: FakeAmazon | None,
        matcher: FakeMatcher | None = None,
        config: AppConfig | None = None,
        more: Sequence[FakeAmazon] = (),
        csv_folder: Path | None = None,
    ) -> None:
        self.store, self.shop, self.amazon = store, shop, amazon
        self.matcher = matcher or FakeMatcher()
        self.seen: list[ScanProgress] = []
        self._next = 0
        self._changed = threading.Condition()
        self.controller = Controller(
            store,
            config or AppConfig(),
            Components(
                lambda source, cfg: self.shop,
                lambda source, cfg: [self.amazon, *more] if self.amazon else [],
                lambda source, cfg: self.matcher,
                lambda cfg: [],
            ),
            csv_folder,
        )
        self.controller.subscribe(self._on_progress)

    def _on_progress(self, progress: ScanProgress) -> None:
        with self._changed:
            self.seen.append(progress)
            self._changed.notify_all()

    def wait(self, condition: Callable[[ScanProgress], bool], timeout: float = 10) -> ScanProgress:
        """The next update that meets ``condition`` and was not returned before."""
        with self._changed:

            def find() -> int | None:
                later = range(self._next, len(self.seen))
                return next((i for i in later if condition(self.seen[i])), None)

            if not self._changed.wait_for(lambda: find() is not None, timeout):
                raise AssertionError(f"Timed out. Last update: {self.seen[-1:]}")
            found = find()
            assert found is not None
            self._next = found + 1
            return self.seen[found]

    def finish(self, *states: ScanState) -> ScanProgress:
        return self.wait(lambda p: p.state in (states or (ScanState.COMPLETED,)))

    def scan(self, *inputs: str) -> tuple[int, ScanProgress]:
        """Scan to the end. Returns the last input's scan id and final state."""
        last = self.controller.start(inputs or ("shop.html",))[-1]
        return last, self.wait(lambda p: p.scan_id == last and not p.state.is_active)
