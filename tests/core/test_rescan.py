"""Scanning a store again: search what is new or changed, take over the rest."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from fakes import FakeAmazon, FakeMatcher, FakeStore, Rig, asin, make_listing

from sourcefinder.config import AppConfig
from sourcefinder.db import Store
from sourcefinder.db.codec import fingerprint
from sourcefinder.interfaces import CAP_IDENTIFIER, CAP_IMAGE, CAP_KEYWORD, Blocked, InvalidResponse
from sourcefinder.models import (
    Decision,
    Listing,
    MatchJob,
    MatchResult,
    MatchStatus,
    ResultQuery,
    ResultView,
    ScanProgress,
    ScanState,
    SearchMode,
)

type MakeRig = Callable[..., Rig]

LINK = "https://www.amazon.de/dp/"


class Shop(FakeStore):
    """Its product pages say something that its lists do not, and it counts who reads them."""

    def __init__(self, listings: Sequence[Listing], **options: object) -> None:
        super().__init__(listings, **options)
        self.opened: list[str] = []

    async def enrich(self, listings: Sequence[Listing]) -> list[Listing]:
        await self.step(f"enrich:{len(listings)}")
        self.opened += [x.listing_id for x in listings]
        return [replace(x, brand="Read", enriched=True) for x in listings]


@pytest.fixture
def make_rig(store: Store) -> Iterator[MakeRig]:
    rigs: list[Rig] = []

    def make(count: int = 30, amazon: FakeAmazon | None = None, **options) -> Rig:
        shop = options.pop("shop", None) or Shop([make_listing(i) for i in range(count)])
        rigs.append(Rig(store, shop, amazon or FakeAmazon(), **options))
        return rigs[-1]

    yield make
    for rig in rigs:
        rig.controller.shutdown()


@pytest.fixture(autouse=True)
def fast_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sourcefinder.engine.scan._POLL", 0.02)


def rescan(
    rig: Rig, shop: str = "shop.html", **options
) -> tuple[ScanProgress, list[str], list[str]]:
    """Scan again. Returns the end, what the search was asked, and which pages were opened."""
    rig.amazon.calls.clear()
    rig.shop.opened.clear()
    let_the_clock_move()
    last = rig.controller.start([shop], **options)[-1]
    # The check of stored results may report the earlier scan once more.
    end = rig.wait(lambda p: p.scan_id == last and p.state is ScanState.COMPLETED)
    return end, sorted(rig.amazon.calls), sorted(rig.shop.opened)


def let_the_clock_move() -> None:
    """A full scan tells its own answers from earlier ones by time, which has steps of up to 16 ms
    on Windows."""
    time.sleep(0.03)


def let_time_pass(store: Store, days: float) -> None:
    with store._write() as db:
        db.execute("UPDATE matches SET matched_at = matched_at - ?", (days * 86400,))
        db.execute("UPDATE answers SET stored_at = stored_at - ?", (days * 86400,))


def statuses(rig: Rig) -> dict[str, MatchStatus]:
    return {r.listing_id: r.status for r in rig.controller.results(ResultQuery(), 0, 1000)}


# --------------------------------------------------------------------------- what is searched


def test_unchanged_store_costs_only_its_lists(make_rig: MakeRig) -> None:
    rig = make_rig(30, FakeAmazon(known=20))
    _, first = rig.scan()
    assert first.reused == 0
    end, asked, opened = rescan(rig)
    assert (asked, opened) == ([], [])
    assert (end.discovered, end.scanned, end.matches, end.reused) == (30, 30, 20, 30)


def test_only_new_and_changed_products_are_searched(make_rig: MakeRig) -> None:
    rig = make_rig(30)
    rig.scan()
    listings = rig.shop.listings
    listings[4] = replace(listings[4], price=9.99)
    listings[5] = replace(listings[5], title="Product 500")
    del listings[0]
    rig.shop.listings = [make_listing(77), *listings]
    end, asked, opened = rescan(rig)
    assert asked == ["keyword:Product 500", "keyword:Product 77"]
    assert opened == []  # the title was enough
    assert (end.discovered, end.matches, end.reused) == (30, 30, 28)
    links = set(rig.controller.links())
    assert {LINK + asin(500), LINK + asin(77)} <= links
    assert LINK + asin(5) not in links and LINK + asin(0) not in links


def test_matches_do_not_age(make_rig: MakeRig, store: Store) -> None:
    rig = make_rig(10)
    rig.scan()
    let_time_pass(store, 5000)
    end, asked, _ = rescan(rig)
    assert (asked, end.reused) == ([], 10)


def test_products_without_a_match_get_another_try_after_a_while(
    make_rig: MakeRig, store: Store
) -> None:
    amazon = FakeAmazon(known=6)
    amazon.concurrency = 1
    rig = make_rig(10, amazon)
    rig.scan()
    let_time_pass(store, 29)
    assert rescan(rig)[1] == []
    let_time_pass(store, 2)
    amazon.known = 8
    rig.shop.listings.append(make_listing(5000, enriched=True))
    rig.controller.start(["shop.html"])
    amazon.calls.clear()
    rig.shop.opened.clear()
    end = rig.finish()
    # The answer from back then does not count, but what the product page said does.
    assert amazon.calls[0] == "keyword:Product 5000"  # what is new comes first
    assert sorted(amazon.calls[1:]) == [f"keyword:Product {n}" for n in (6, 7, 8, 9)]
    assert rig.shop.opened == []
    assert (end.scanned, end.matches, end.reused) == (11, 8, 6)
    # The new date counts from now on.
    let_time_pass(store, 20)
    assert rescan(rig)[1] == []


def test_failed_products_are_never_taken_over(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(
        hook=lambda what: InvalidResponse("Garbage") if what.endswith(" 3") else None
    )
    rig = make_rig(20, amazon)
    _, first = rig.scan()
    assert (first.scanned, first.matches, first.errors) == (20, 19, 1)
    amazon.hook = None
    end, asked, _ = rescan(rig)
    assert (end.scanned, end.matches, end.reused) == (20, 20, 19)
    assert asked == ["keyword:Product 3"]


def test_unsearched_products_are_never_taken_over(make_rig: MakeRig) -> None:
    amazon = FakeAmazon()
    amazon.concurrency = 1
    amazon.hook = lambda _: Blocked("Amazon", retry_after=3600) if len(amazon.calls) > 11 else None
    rig = make_rig(20, amazon)
    rig.controller.start(["shop.html"])
    rig.wait(lambda p: p.state is ScanState.WAITING and p.scanned == 11)
    rig.controller.stop()
    rig.finish(ScanState.STOPPED)

    amazon.hook = None
    rig.controller.resume()  # no more waiting for the block
    end, asked, _ = rescan(rig)
    assert (end.scanned, end.matches, end.reused) == (20, 20, 11)
    assert len(asked) == 9


def test_what_is_known_is_there_before_anything_is_searched(make_rig: MakeRig) -> None:
    rig = make_rig(40)
    rig.scan()
    rig.shop.listings = [make_listing(100 + n) for n in range(60)] + rig.shop.listings
    rig.amazon.hook = lambda what: Blocked("Amazon", retry_after=3600)
    (scan_id,) = rig.controller.start(["shop.html"])
    waiting = rig.wait(lambda p: p.state is ScanState.WAITING and p.discovery_done)
    assert (waiting.discovered, waiting.scanned, waiting.matches) == (100, 40, 40)
    assert len(rig.controller.links([scan_id])) == 40


def test_time_estimate_leaves_out_what_is_known(make_rig: MakeRig) -> None:
    rig = make_rig(1000, FakeAmazon())
    rig.scan()
    rig.shop.listings += [make_listing(5000 + n) for n in range(120)]
    rig.amazon.delay = 0.2  # 20 a second
    rig.seen.clear()
    rig.controller.start(["shop.html"])
    rig.wait(lambda p: p.eta_seconds is not None, timeout=20)
    estimates = [p.eta_seconds for p in rig.seen if p.eta_seconds is not None]
    assert 0 < estimates[0] < 15


def test_an_interrupted_second_scan_continues(make_rig: MakeRig) -> None:
    rig = make_rig(100, FakeAmazon(known=80))
    rig.scan()
    rig.shop.listings += [make_listing(5000 + n) for n in range(20)]
    failed = threading.Event()

    def fail(what: str) -> Exception | None:
        if what == "page:60" and not failed.is_set():
            failed.set()
            return Blocked("eBay", retry_after=3600)
        return None

    rig.shop.hook = fail
    (scan_id,) = rig.controller.start(["shop.html"])
    rig.wait(lambda p: p.scan_id == scan_id and p.reused == 60)
    rig.controller.stop()
    rig.finish(ScanState.STOPPED)
    rig.amazon.calls.clear()
    rig.controller.resume([scan_id])
    end = rig.finish()
    assert (end.discovered, end.scanned, end.reused, end.matches) == (120, 120, 100, 80)
    assert len(rig.amazon.calls) == 20


def test_the_oldest_scan_can_be_deleted(make_rig: MakeRig) -> None:
    rig = make_rig(10, FakeAmazon(known=5))
    first, _ = rig.scan()
    rescan(rig)
    rig.controller.remove(first)
    end, asked, opened = rescan(rig)
    assert (end.reused, asked, opened) == (10, [], [])


def test_details_come_along(make_rig: MakeRig) -> None:
    rig = make_rig(3, FakeAmazon(known=0))
    rig.scan()
    rig.shop.listings = [replace(x, price=5.0) for x in rig.shop.listings]
    rescan(rig)
    newest = rig.controller.scans()[0]
    item = rig.controller.detail(newest.scan_id, "id-1")
    assert item is not None
    assert (item.listing.brand, item.listing.price, item.listing.enriched) == ("Read", 5.0, True)


def test_demo_and_real_scans_do_not_mix(make_rig: MakeRig) -> None:
    rig = make_rig(5)
    rig.controller.start(["shop.html"], demo=True)
    rig.finish()
    assert rescan(rig)[0].reused == 0


# --------------------------------------------------------------------------- other settings


def test_a_change_of_settings_needs_no_search(make_rig: MakeRig, store: Store) -> None:
    amazon = FakeAmazon(known=6, capabilities=(CAP_IDENTIFIER, CAP_KEYWORD))
    rig = make_rig(10, amazon)
    rig.scan()
    let_time_pass(store, 10)
    config = AppConfig()
    config = replace(config, matching=replace(config.matching, exact_threshold=95.0))
    rig.controller.apply_config(config)
    rig.matcher.batches.clear()
    end, asked, opened = rescan(rig)
    assert (asked, opened) == ([], [])
    # Those that have candidates are decided anew, by the scan or by the check of stored results.
    assert sum(rig.matcher.batches) >= 6
    assert end.matches == 6


def test_speed_settings_change_nothing(make_rig: MakeRig) -> None:
    rig = make_rig(5)
    rig.scan()
    config = AppConfig()
    config = replace(config, matching=replace(config.matching, device="cpu", image_batch_size=1))
    rig.controller.apply_config(config)
    assert rescan(rig)[0].reused == 5


def test_an_exact_match_does_not_survive_a_stricter_matcher(make_rig: MakeRig) -> None:
    class Strict(FakeMatcher):
        version = "strict"

        def match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
            return [replace(r, status=MatchStatus.REVIEW) for r in super().match_batch(jobs)]

    rig = make_rig(8)
    rig.scan()
    assert len(rig.controller.links()) == 8
    rig.matcher = Strict()
    end, asked, opened = rescan(rig)
    # The stored answers do, but what the product pages say is needed now. The check of stored
    # results runs beside the scan. What it has put up for review before is taken over.
    assert (asked, len(opened)) == ([], 8 - end.reused)
    assert (end.matches, end.review) == (0, 8)
    assert rig.controller.links() == []


def test_another_search_mode_searches_only_what_has_no_match(make_rig: MakeRig) -> None:
    listings = [make_listing(n, image_urls=(str(n),)) for n in range(10)]
    amazon, lens = FakeAmazon(known=7), FakeAmazon(capabilities=(CAP_IMAGE,))
    lens.name = "lens"
    config = AppConfig()
    config = replace(config, search=replace(config.search, use_lens=False))
    rig = make_rig(shop=Shop(listings), amazon=amazon, more=[lens], config=config)
    _, first = rig.scan()
    assert first.matches == 7
    end, asked, _ = rescan(rig, mode=SearchMode.IMAGE)
    assert (asked, sorted(lens.calls)) == ([], ["image:7", "image:8", "image:9"])
    assert (end.matches, end.reused) == (10, 7)


def test_turning_the_picture_search_on_searches_the_rest(make_rig: MakeRig) -> None:
    listings = [make_listing(n, image_urls=(str(n),)) for n in range(10)]
    amazon = FakeAmazon(known=7)
    lens = FakeAmazon(capabilities=(CAP_IMAGE,))
    lens.name = "lens"
    config = AppConfig()
    without = replace(config, search=replace(config.search, use_lens=False))
    rig = make_rig(shop=Shop(listings), amazon=amazon, more=[lens], config=without)
    rig.scan()
    assert lens.calls == []
    rig.controller.apply_config(config)
    end, asked, opened = rescan(rig)
    assert (asked, opened, sorted(lens.calls)) == ([], [], ["image:7", "image:8", "image:9"])
    assert end.matches == 10


# --------------------------------------------------------------------------- a full scan


def test_a_full_scan_searches_everything_again(make_rig: MakeRig) -> None:
    rig = make_rig(20, FakeAmazon(known=10))
    rig.scan()
    rig.controller.reject("id-1", asin(1))
    rig.controller.assign("id-15", "B08N5WRWNW")
    rig.amazon.known = 12
    rig.shop.listings.append(make_listing(15))  # listed twice, searched once
    rig.shop.listings[-1] = replace(rig.shop.listings[-1], listing_id="twin")
    end, asked, opened = rescan(rig, full=True)
    assert asked == sorted(f"keyword:Product {n}" for n in range(20))
    assert len(opened) == 8  # those that neither Amazon nor the user has settled
    assert end.reused == 0
    # What the user decided still holds.
    assert end.matches == 12 - 1 + 1
    assert LINK + asin(1) not in rig.controller.links()
    assert LINK + "B08N5WRWNW" in rig.controller.links()
    # And the next normal scan builds on the full one.
    assert rescan(rig)[1] == []


def test_a_full_scan_continues_with_its_own_answers(make_rig: MakeRig) -> None:
    amazon = FakeAmazon()
    rig = make_rig(200, amazon)
    rig.scan()
    amazon.calls.clear()
    amazon.hold_after = 100
    let_the_clock_move()
    (scan_id,) = rig.controller.start(["shop.html"], full=True)
    rig.wait(lambda p: p.scan_id == scan_id and p.scanned > 20)
    rig.controller.stop()
    rig.finish(ScanState.STOPPED)
    amazon.release()
    rig.controller.resume([scan_id])
    assert rig.finish().matches == 200
    assert 200 <= len(amazon.calls) <= 200 + 2 * amazon.concurrency


# --------------------------------------------------------------------------- the user's decisions


def test_what_the_user_has_settled_is_not_searched_again(make_rig: MakeRig, store: Store) -> None:
    rig = make_rig(4, FakeAmazon(known=2))
    rig.scan()
    rig.controller.assign("id-3", "B08N5WRWNW")
    let_time_pass(store, 100)
    end, asked, _ = rescan(rig)
    assert asked == ["keyword:Product 2"]
    assert end.matches == 3
    (row,) = [r for r in rig.controller.results(ResultQuery()) if r.listing_id == "id-3"]
    assert (row.decision, row.asin) == (Decision.APPROVED, "B08N5WRWNW")
    # Taking the approval back works in the new scan as well.
    rig.controller.clear_decision("id-3")
    assert statuses(rig)["id-3"] is MatchStatus.NOT_FOUND
    assert len(rig.controller.links()) == 2


def test_an_approval_ends_when_the_listing_changes(make_rig: MakeRig) -> None:
    rig = make_rig(2, FakeAmazon(known=0))
    rig.scan()
    rig.controller.assign("id-1", "B08N5WRWNW")
    rig.shop.listings[1] = replace(rig.shop.listings[1], title="Product 9")
    end, asked, _ = rescan(rig)
    assert asked == ["keyword:Product 9"]
    assert end.matches == 0


# --------------------------------------------------------------------------- one question, one page


def gtin(number: int) -> str:
    body = f"{number + 400000000000:013d}"
    check = -sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(body)) % 10
    return body + str(check)


def test_the_same_question_at_the_same_time_is_asked_once(make_rig: MakeRig) -> None:
    listings = [make_listing(n) for n in range(5)]
    shop = Shop([replace(x, listing_id=f"{x.listing_id}-{n}") for x in listings for n in range(6)])
    rig = make_rig(shop=shop, amazon=FakeAmazon(delay=0.05))
    _, end = rig.scan()
    assert (end.matches, end.unique_links) == (30, 5)
    assert len(rig.amazon.calls) == 5


def test_the_same_product_in_two_stores_is_searched_once(make_rig: MakeRig) -> None:
    class Amazon(FakeAmazon):
        def _find(self, number: int):
            return [replace(c, asin=asin(number % 1000)) for c in super()._find(number)]

    def store_of(name: str) -> list[Listing]:
        title = "Product {}" if name == "a" else "The same, in other words: Product {}"
        return [
            Listing(
                f"{name}-{n}", name, title.format(400000000000 + n), gtins=(gtin(n),), enriched=True
            )
            for n in range(12)
        ]

    class ByCode(FakeMatcher):
        def match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
            return [
                MatchResult(j.listing.listing_id, MatchStatus.EXACT, 99.0, j.candidates[0])
                for j in jobs
            ]

    amazon = Amazon(known=10**13, capabilities=(CAP_IDENTIFIER, CAP_KEYWORD), delay=0.02)
    amazon.identifier_batch_size = 1
    rig = make_rig(shop=Shop(store_of("a")), amazon=amazon, matcher=ByCode())
    _, end = rig.scan("a")
    assert (end.matches, len(amazon.calls)) == (12, 12)
    rig.shop.listings = store_of("b")
    end, asked, _ = rescan(rig, "b")
    assert (end.matches, end.reused, asked) == (12, 0, [])
    total = rig.controller.progress()
    assert total is not None and (total.matches, total.unique_links) == (24, 12)


def test_a_block_is_met_once_by_listings_with_the_same_question(make_rig: MakeRig) -> None:
    listings = [replace(make_listing(1), listing_id=f"id-{n}") for n in range(20)]
    amazon = FakeAmazon(hook=lambda what: Blocked("Amazon", retry_after=3600), delay=0.05)
    rig = make_rig(shop=Shop(listings), amazon=amazon)
    (scan_id,) = rig.controller.start(["shop.html"])
    rig.wait(lambda p: p.state is ScanState.WAITING and p.unsearched == 20)
    assert len(amazon.calls) == 1
    amazon.hook = None
    rig.controller.resume([scan_id])
    assert rig.finish().matches == 20
    assert len(amazon.calls) == 2


# --------------------------------------------------------------------------- links and stores


def test_an_export_can_hold_only_new_links(make_rig: MakeRig, tmp_path: Path) -> None:
    rig = make_rig(5)
    controller, path = rig.controller, tmp_path / "links.csv"
    first, end = rig.scan()
    assert end.new_links == 5
    report = controller.export(path, scan_ids=[first], only_new=True)
    assert (report.count, report.exported_before) == (5, 0)
    # The same scan gives the same file again.
    assert controller.export(path, scan_ids=[first], only_new=True).count == 5

    rig.shop.listings += [make_listing(50), make_listing(51)]
    second, end = rig.scan()
    assert (end.unique_links, end.new_links) == (7, 2)
    for _ in range(2):
        report = controller.export(path, scan_ids=[second], only_new=True)
        assert (report.count, report.exported_before) == (2, 5)
        assert path.read_text("utf-8").split() == [LINK + asin(50), LINK + asin(51)]
    assert controller.export(path, scan_ids=[second]).count == 7

    third, end = rig.scan()
    assert (end.unique_links, end.new_links) == (7, 0)
    kept = path.read_bytes()
    with pytest.raises(ValueError, match="no new links"):
        controller.export(path, scan_ids=[third], only_new=True)
    assert path.read_bytes() == kept


def test_links_never_exported_stay_new(make_rig: MakeRig) -> None:
    rig = make_rig(5)
    rig.scan()
    _, end = rig.scan()
    assert (end.reused, end.new_links) == (5, 5)


def test_a_link_exported_for_another_store_is_not_new(make_rig: MakeRig, tmp_path: Path) -> None:
    rig = make_rig(5)
    first, _ = rig.scan("a")
    rig.controller.export(tmp_path / "a.csv", scan_ids=[first], only_new=True)
    rig.shop.listings = [
        replace(make_listing(n), listing_id=f"other-{n}", seller="b") for n in range(3, 9)
    ]
    second, end = rig.scan("b")
    assert (end.unique_links, end.new_links) == (6, 4)
    report = rig.controller.export(tmp_path / "b.csv", scan_ids=[second], only_new=True)
    assert (report.count, report.exported_before) == (4, 2)


def test_every_store_counts_once(make_rig: MakeRig) -> None:
    rig = make_rig(10)
    a1, _ = rig.scan("a")
    b1, _ = rig.scan("b")
    del rig.shop.listings[0]
    a2, _ = rig.scan("a")
    assert {s.scan_id: s.outdated for s in rig.controller.scans()} == {
        a1: True,
        b1: False,
        a2: False,
    }
    total = rig.controller.progress()
    assert total is not None and total.discovered == 19
    assert rig.controller.result_count(ResultQuery(view=ResultView.LINKS)) == 19


def test_a_scan_replaces_the_old_one_when_it_can_stand_in_for_it(make_rig: MakeRig) -> None:
    rig = make_rig(10)
    first, _ = rig.scan()

    def outdated() -> bool:
        return next(s.outdated for s in rig.controller.scans() if s.scan_id == first)

    rig.shop.hook = lambda what: Blocked("eBay", retry_after=3600) if what == "page:0" else None
    rig.controller.start(["shop.html"])
    rig.wait(lambda p: p.state is ScanState.WAITING)
    assert not outdated()
    rig.controller.stop()
    rig.finish(ScanState.STOPPED)

    rig.shop.hook = None
    rig.controller.resume()  # no more waiting for the block
    rig.amazon.hook = lambda what: Blocked("Amazon", retry_after=3600)
    rig.controller.start(["shop.html"], full=True)
    rig.wait(lambda p: p.state is ScanState.WAITING and p.discovery_done)
    assert not outdated()
    assert len(rig.controller.links()) == 10
    rig.amazon.hook = None
    rig.controller.resume()
    rig.finish()
    assert outdated()


# --------------------------------------------------------------------------- what counts as changed


def test_the_same_picture_under_another_address_is_no_change() -> None:
    def seen(url: str) -> str:
        return fingerprint(make_listing(1, image_urls=(url,)))

    host = "https://i.ebayimg.com"
    same = {
        seen(f"{host}/images/g/AbC~123/s-l1600.jpg"),
        seen(f"{host}/images/g/AbC~123/s-l1600.webp"),
        seen(f"{host}/thumbs/images/g/AbC~123/s-l300.jpg"),
        seen(f"{host}/00/s/MTYwMFgxNjAw/z/AbC~123/$_57.JPG"),
    }
    assert len(same) == 1
    assert seen(f"{host}/images/g/XyZ~123/s-l1600.jpg") not in same
    assert seen(f"{host}/a.jpg") != seen(f"{host}/b.jpg")
    assert seen("https://example.com/g/1/a.jpg") != seen("https://example.com/g/1/b.jpg")


def test_counts_of_finished_scans_follow_decisions_and_exports(
    make_rig: MakeRig, tmp_path: Path
) -> None:
    rig = make_rig(5, FakeAmazon(known=3))
    rig.scan()

    def counts() -> tuple[int, int]:
        progress = rig.controller.scans()[-1].progress
        return progress.matches, progress.new_links

    assert counts() == (3, 3)
    rig.controller.reject("id-0", asin(0))
    assert counts() == (2, 2)
    rig.controller.clear_decision("id-0")
    rig.controller.assign("id-4", "B08N5WRWNW")
    assert counts() == (4, 4)
    rig.scan()
    second = rig.controller.scans()[0].scan_id
    rig.controller.export(tmp_path / "links.csv", scan_ids=[second])
    assert rig.controller.scans()[0].progress.new_links == 4
    assert counts() == (4, 0)
