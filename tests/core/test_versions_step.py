"""Amazon showed another size of the product: its page is read instead of asking three sites."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace

import pytest
from fakes import FakeAmazon, FakeMatcher, FakeStore, Rig, asin, make_listing

from sourcefinder.db import Store
from sourcefinder.engine import scan as scan_module
from sourcefinder.engine.scan import _news
from sourcefinder.interfaces import (
    CAP_IMAGE,
    CAP_KEYWORD,
    CAP_PRODUCT,
    InvalidResponse,
    PageFailed,
)
from sourcefinder.models import Candidate, MatchJob, MatchResult, MatchStatus

SHOWN = asin(900)


class Amazon(FakeAmazon):
    """The search shows every product in size S. ``pages``: the titles on a product's own page."""

    def __init__(self, pages: dict[str, list[str]], **options: object) -> None:
        super().__init__(capabilities=(CAP_KEYWORD, CAP_PRODUCT), **options)  # type: ignore[arg-type]
        self.pages = pages

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]:
        await self.step(f"{CAP_KEYWORD}:{query}")
        return [Candidate(SHOWN, "Product S")]

    async def by_product(self, asin: str) -> list[Candidate]:
        await self.step(f"{CAP_PRODUCT}:{asin}")
        titles = self.pages.get(asin, [])
        first = [Candidate(asin, "Product S", brand="Acme")] if titles else []
        return first + [Candidate(f"B{n:09d}", t, brand="Acme") for n, t in enumerate(titles)]


class Sizes(FakeMatcher):
    """Wants to see the page of the first product that has not been read."""

    def match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
        return [
            r
            if r.status is MatchStatus.EXACT
            else replace(
                r,
                status=MatchStatus.REVIEW,
                candidate=j.candidates[0],
                look_at=next((c.asin for c in j.candidates if not c.brand), None),
            )
            for r, j in zip(super().match_batch(jobs), jobs, strict=True)
        ]


@pytest.fixture
def scan(store: Store, monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    monkeypatch.setattr(scan_module, "_POLL", 0.02)
    monkeypatch.setattr(scan_module, "_ANOTHER_TRY", 0.02)
    monkeypatch.setattr("sourcefinder.engine.gate._MAX_BACKOFF", 0.02)
    monkeypatch.setattr("sourcefinder.engine.gate._OUTAGE_PAUSE", 0.05)
    rigs: list[Rig] = []

    def run(amazon: Amazon, count: int = 1) -> Rig:
        google = FakeAmazon(capabilities=(CAP_IMAGE,))
        google.name = "lens"
        listings = [make_listing(n, image_urls=(str(n),)) for n in range(count)]
        rigs.append(Rig(store, FakeStore(listings), amazon, Sizes(), more=(google,)))
        rigs[-1].google = google  # type: ignore[attr-defined]
        _, rigs[-1].end = rigs[-1].scan()  # type: ignore[attr-defined]
        return rigs[-1]

    yield run
    for rig in rigs:
        rig.controller.shutdown()


def asked(rig: Rig) -> list[str]:
    return [c for c in rig.amazon.calls if c.startswith(CAP_PRODUCT)]  # type: ignore[union-attr]


def test_the_page_settles_it_before_other_sites_are_asked(scan) -> None:  # type: ignore[no-untyped-def]
    rig = scan(Amazon({SHOWN: ["Product 0", "Product 1", "Product 2"]}), count=3)
    assert rig.end.matches == 3
    assert asked(rig) == [f"product:{SHOWN}"]  # one page serves all three
    assert not [c for c in rig.shop.calls if c.startswith("enrich")]
    assert rig.google.calls == []


@pytest.mark.parametrize("titles", [[], ["Product X"]])
def test_a_page_is_read_once_and_the_search_goes_on(scan, titles) -> None:  # type: ignore[no-untyped-def]
    rig = scan(Amazon({SHOWN: titles}))
    assert rig.end.matches == 0
    assert asked(rig) == [f"product:{SHOWN}"]
    assert [c for c in rig.shop.calls if c.startswith("enrich")] == ["enrich:1"]


@pytest.mark.parametrize("error", [InvalidResponse("new layout"), PageFailed("HTTP 503")])
def test_a_page_that_fails_does_not_spoil_the_result(scan, error) -> None:  # type: ignore[no-untyped-def]
    rig = scan(Amazon({}, hook=lambda what: error if what.startswith(CAP_PRODUCT) else None))
    assert (rig.end.scanned, rig.end.review, rig.end.errors) == (1, 1, 0)


def test_details_are_added_to_what_the_search_found() -> None:
    code, other = "04006381333931", "05000000000005"
    searched = Candidate("B1", "S", ("card",), (code,), source="search", by_picture=True)
    known = {"B1": searched}
    page = Candidate("B1", "Long", (), brand="Acme", source="page")
    (merged,) = _news(known, [page]).values()
    # The code was only searched for, so its source stays with it.
    assert (merged.title, merged.gtins, merged.source) == ("Long", (code,), "search")
    assert merged.by_picture and merged.image_urls == ("card",)
    (merged,) = _news(known, [replace(page, gtins=(other,))]).values()
    assert (merged.gtins, merged.source) == ((other,), "page")
    assert _news({"B1": merged}, [page]) == {}
