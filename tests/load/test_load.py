"""Synthetic load: does the engine keep up with large stores, and at what cost?

Demo data and a matcher that knows the answers, so this measures discovery, the queue, the
database and the result queries. It says nothing about matching accuracy, nor about the speed
of a real scan, which is set by the waiting time between page loads.

Run with ``pytest -m load -s tests/load``.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from sourcefinder.config import AppConfig
from sourcefinder.db import Store
from sourcefinder.engine import Components, Controller
from sourcefinder.identifiers import normalize_gtin
from sourcefinder.models import (
    Candidate,
    Listing,
    MatchJob,
    MatchResult,
    MatchStatus,
    ResultQuery,
    ResultView,
)
from sourcefinder.providers.demo import DemoCandidateProvider, DemoListingProvider, demo_truth

pytestmark = pytest.mark.load


class KnowsTheAnswer:
    version = "load-test"

    def identifiers(self, listing: Listing) -> list[str]:
        return [code for code in map(normalize_gtin, listing.gtins) if code]

    def queries(self, listing: Listing) -> list[str]:
        return [listing.title]

    async def prepare(self, listing: Listing, candidates: Sequence[Candidate]) -> object:
        return None

    def match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
        results = []
        for job in jobs:
            truth = demo_truth(job.listing.listing_id)
            found = next((c for c in job.candidates if c.asin == truth), None)
            status = MatchStatus.EXACT if found else MatchStatus.NOT_FOUND
            results.append(MatchResult(job.listing.listing_id, status, 100.0, found))
        return results

    def close(self) -> None: ...


def peak_memory() -> str:
    if sys.platform != "linux":
        return "peak memory not measured"
    import resource

    return f"peak memory {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e3:.0f} MB"


def database_size(folder: Path) -> float:
    return sum(p.stat().st_size for p in folder.glob("load.db*")) / 1e6


def timed(work) -> float:
    started = time.perf_counter()
    work()
    return (time.perf_counter() - started) * 1000


@pytest.mark.parametrize("count", [1_000, 10_000, 100_000])
def test_large_store(tmp_path: Path, count: int) -> None:
    store = Store(tmp_path / "load.db")
    controller = Controller(
        store,
        AppConfig(),
        Components(
            lambda source, config: DemoListingProvider(delay=0),
            lambda source, config: [DemoCandidateProvider(delay=0)],
            lambda source, config: KnowsTheAnswer(),
            lambda config: [],
        ),
    )
    gaps: list[float] = []
    last = time.perf_counter()

    def on_progress(_: object) -> None:
        nonlocal last
        now = time.perf_counter()
        gaps.append(now - last)
        last = now

    controller.subscribe(on_progress)
    started = time.perf_counter()
    (scan_id,) = controller.start([f"demo:{count}"], demo=True)
    pages: list[float] = []
    query = ResultQuery((scan_id,))
    while (progress := controller.progress([scan_id])) and progress.state.is_active:
        # What an open window does meanwhile: count and read a page from the end.
        pages.append(
            timed(lambda: controller.results(query, max(0, controller.result_count(query) - 200)))
        )
        time.sleep(0.5)
    seconds = time.perf_counter() - started

    assert progress is not None
    expected = {demo_truth(f"demo-0000-{n}") for n in range(count)} - {None}
    links = controller.links([scan_id])
    assert (progress.discovered, progress.scanned, progress.errors) == (count, count, 0)
    assert len(links) == len(set(links)) == len(expected) == progress.unique_links

    export = tmp_path / "links.csv"
    middle = count // 2
    timings = {
        "page during scan (max)": max(pages, default=0.0),
        "page in the middle": timed(lambda: controller.results(query, middle)),
        "links view, last page": timed(
            lambda: controller.results(
                ResultQuery((scan_id,), ResultView.LINKS), max(0, len(links) - 200)
            )
        ),
        "text search": timed(lambda: controller.result_count(ResultQuery((scan_id,), text="rot"))),
        "sorted by confidence": timed(
            lambda: controller.results(ResultQuery((scan_id,), sort="confidence", descending=True))
        ),
        "counters": timed(lambda: controller.progress([scan_id])),
        "export": timed(lambda: controller.export(export, scan_ids=[scan_id])),
    }
    size = database_size(tmp_path)

    started = time.perf_counter()
    (again,) = controller.start([f"demo:{count}"], demo=True)
    while (progress := controller.progress([again])) and progress.state.is_active:
        time.sleep(0.1)
    seconds_again = time.perf_counter() - started
    assert progress is not None
    assert (progress.scanned, progress.reused, progress.errors) == (count, count, 0)
    assert set(controller.links([again])) == set(links)
    controller.shutdown()
    print(
        f"\n{count:>7,} listings: {seconds:.1f} s, {count / seconds:,.0f}/s, "
        f"{len(links):,} links, database {size:.0f} MB, {peak_memory()}, "
        f"longest gap between updates {max(gaps):.2f} s"
    )
    print(
        f"        the same store again: {seconds_again:.1f} s, "
        f"database {database_size(tmp_path):.0f} MB"
    )
    for name, value in timings.items():
        print(f"        {name}: {value:.0f} ms")
