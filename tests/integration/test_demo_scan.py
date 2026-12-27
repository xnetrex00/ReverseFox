"""The whole app without a window: demo store, engine, real matcher, export.

The demo catalogue is invented. These tests show that the parts work together and that known
conflicts are refused; they say nothing about accuracy on real stores.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from sourcefinder.engine import Controller
from sourcefinder.models import (
    ExportFormat,
    MatchStatus,
    ResultQuery,
    ResultView,
    ScanProgress,
    SearchMode,
)
from sourcefinder.providers.demo import demo_truth


def run(
    controller: Controller, text: str, mode: SearchMode = SearchMode.CASCADE
) -> tuple[int, ScanProgress]:
    (scan_id,) = controller.start([text], demo=True, mode=mode)
    return scan_id, wait(controller, scan_id)


def wait(controller: Controller, scan_id: int, timeout: float = 60) -> ScanProgress:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        progress = controller.progress([scan_id])
        if progress is not None and not progress.state.is_active:
            return progress
        time.sleep(0.05)
    raise AssertionError(f"Not finished: {controller.progress([scan_id])}")


@pytest.mark.parametrize("mode", SearchMode)
def test_demo_store_from_start_to_csv(
    controller: Controller, tmp_path: Path, mode: SearchMode
) -> None:
    scan_id, end = run(controller, "demo:100", mode)
    assert (end.discovered, end.scanned, end.errors, end.unsearched) == (100, 100, 0, 0)
    assert end.coverage_complete

    rows = controller.results(ResultQuery((scan_id,)), 0, 1000)
    exact = [r for r in rows if r.status is MatchStatus.EXACT]
    wrong = [r for r in exact if r.asin != demo_truth(r.listing_id)]
    assert wrong == []
    findable = [r for r in rows if demo_truth(r.listing_id)]
    assert len(exact) >= 0.8 * len(findable)

    path = tmp_path / "links.csv"
    report = controller.export(path, ExportFormat.CSV, scan_ids=[scan_id])
    lines = path.read_text("utf-8").splitlines()
    truth = {demo_truth(r.listing_id) for r in exact}
    assert set(lines) == {f"https://www.amazon.de/dp/{asin}" for asin in truth}
    assert len(lines) == len(set(lines)) == report.count == end.unique_links
    assert report.duplicates == len(exact) - len(lines) > 0
    # Demo links are never part of the export over all stores.
    assert controller.links() == []


def test_the_same_store_gives_the_same_results(controller: Controller) -> None:
    """Whatever order the searches happen to finish in."""

    def judged(scan_id: int) -> dict[str, tuple[object, ...]]:
        found = {}
        for row in controller.results(ResultQuery((scan_id,)), 0, 1000):
            item = controller.detail(scan_id, row.listing_id)
            assert item is not None
            found[row.listing_id] = (row.status, row.asin, row.confidence, item.result.evidence)
        return found

    first, _ = run(controller, "demo:400")
    (second,) = controller.start(["demo:400"], demo=True, full=True)
    end = wait(controller, second)
    assert (end.scanned, end.reused) == (400, 0)
    assert judged(first) == judged(second)


def test_stores_that_share_products_share_links(controller: Controller) -> None:
    first, _ = run(controller, "demo:40:north")
    second, _ = run(controller, "demo:140:south")
    one, two = set(controller.links([first])), set(controller.links([second]))
    assert one & two, "named demo stores overlap"
    both = controller.links([first, second])
    assert len(both) == len(set(both)) == len(one | two)


def test_approving_an_uncertain_match_adds_its_link(controller: Controller) -> None:
    scan_id, _ = run(controller, "demo:100")
    review = controller.results(ResultQuery((scan_id,), ResultView.REVIEW), 0, 1)
    assert review, "the demo store always has listings with a foreign EAN"
    item = controller.detail(scan_id, review[0].listing_id)
    assert item is not None and item.result.candidate is not None
    assert item.listing.image_urls and item.result.evidence
    before = controller.links([scan_id])
    controller.approve(item.row.listing_id, item.result.candidate.asin)
    link = f"https://www.amazon.de/dp/{item.result.candidate.asin}"
    assert link not in before
    assert link in controller.links([scan_id])
