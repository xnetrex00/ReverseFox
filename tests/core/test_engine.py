from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeAmazon, FakeMatcher, FakeStore, Rig, asin, make_listing

from sourcefinder.config import AppConfig
from sourcefinder.db import Store
from sourcefinder.engine import scan as scan_module
from sourcefinder.engine.scan import _news
from sourcefinder.interfaces import (
    CAP_IDENTIFIER,
    CAP_IMAGE,
    CAP_KEYWORD,
    AuthError,
    Blocked,
    InvalidResponse,
    NotConfigured,
    PageFailed,
    ProviderUnavailable,
    QuotaExceeded,
    RateLimited,
    SellerNotFound,
)
from sourcefinder.models import (
    Candidate,
    Decision,
    ExportFormat,
    Issue,
    Listing,
    MatchJob,
    MatchStatus,
    ResultQuery,
    ResultView,
    ScanState,
    SearchMode,
)

type MakeRig = Callable[..., Rig]


@pytest.fixture
def make_rig(store: Store) -> Iterator[MakeRig]:
    rigs: list[Rig] = []

    def make(count: int = 30, amazon: FakeAmazon | None = None, **options) -> Rig:
        shop = options.pop("shop", None) or FakeStore([make_listing(i) for i in range(count)])
        amazon = FakeAmazon() if amazon is None and not options.pop("no_amazon", False) else amazon
        rigs.append(Rig(store, shop, amazon, **options))
        return rigs[-1]

    yield make
    for rig in rigs:
        rig.controller.shutdown()


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sourcefinder.engine.gate._MAX_BACKOFF", 0.02)
    monkeypatch.setattr("sourcefinder.engine.gate._OUTAGE_PAUSE", 0.05)
    monkeypatch.setattr("sourcefinder.engine.gate._START_PAUSES", ())
    monkeypatch.setattr("sourcefinder.engine.scan._POLL", 0.02)


def once(target: str, error: Exception) -> Callable[[str], Exception | None]:
    """Fail the first call whose name starts with ``target``."""
    left = [error]
    return lambda what: left.pop() if what.startswith(target) and left else None


# --------------------------------------------------------------------------- the normal case


def test_scan_finds_matches_and_reports_progress(make_rig: MakeRig, tmp_path: Path) -> None:
    rig = make_rig(35, FakeAmazon(known=30))
    _, end = rig.scan()
    assert end.state is ScanState.COMPLETED
    assert (end.discovered, end.scanned, end.matches, end.unique_links) == (35, 35, 30, 30)
    assert (end.errors, end.unsearched, end.message) == (0, 0, "")
    assert end.discovery_done and end.coverage_complete
    assert end.seller == "shop"

    report = rig.controller.export(tmp_path / "links.csv", ExportFormat.CSV)
    lines = (tmp_path / "links.csv").read_text("utf-8").splitlines()
    assert report.count == len(lines) == 30
    assert sorted(lines) == [f"https://www.amazon.de/dp/{asin(i)}" for i in range(30)]
    assert rig.shop.calls[-1] == "closed" and rig.amazon is not None and rig.amazon.closed


def test_matching_runs_in_batches_on_its_own_thread(make_rig: MakeRig) -> None:
    rig = make_rig(200)
    rig.scan()
    assert sum(rig.matcher.batches) == 200
    assert max(rig.matcher.batches) > 1
    assert len(rig.matcher.threads) == 1


def test_one_query_per_listing_by_default(make_rig: MakeRig) -> None:
    rig = make_rig(5, FakeAmazon(known=0))
    rig.scan()
    assert rig.amazon is not None
    assert len(rig.amazon.calls) == 5


def test_codes_are_looked_up_in_batches_before_keywords(make_rig: MakeRig) -> None:
    # 13 digits: number * 10 + check digit, as 14 digits like Matcher.identifiers returns them
    def gtin(n: int) -> str:
        body = f"{n + 400000000000:013d}"
        check = -sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(body)) % 10
        return body + str(check)

    numbers = [400000000000 + n for n in range(20)]
    listings = [
        Listing(f"id-{n}", "shop", f"Product {number}", gtins=(gtin(n),))
        for n, number in enumerate(numbers)
    ]

    class Amazon(FakeAmazon):
        def _find(self, number: int):
            found = super()._find(number)
            return [replace(c, asin=asin(number % 1000)) for c in found]

    amazon = Amazon(known=10**13, capabilities=(CAP_IDENTIFIER, CAP_KEYWORD))
    rig = make_rig(shop=FakeStore(listings), amazon=amazon)
    _, end = rig.scan()
    assert end.matches == 20
    assert {c.split(":")[0] for c in amazon.calls} == {CAP_IDENTIFIER}
    assert len(amazon.calls) < 20


def test_pictures_are_searched_only_when_nothing_else_worked(make_rig: MakeRig) -> None:
    listings = [make_listing(i, image_urls=(str(i),)) for i in range(10)]
    amazon = FakeAmazon(known=8, capabilities=(CAP_KEYWORD, CAP_IMAGE))
    rig = make_rig(shop=FakeStore(listings), amazon=amazon)
    _, end = rig.scan()
    assert end.matches == 10
    assert sorted(c for c in amazon.calls if c.startswith(CAP_IMAGE)) == ["image:8", "image:9"]


def test_several_stores_run_one_after_another(make_rig: MakeRig) -> None:
    rig = make_rig(12)
    second, _ = rig.scan("a.html", "b.html")
    scans = rig.controller.scans()
    assert [s.progress.state for s in scans] == [ScanState.COMPLETED] * 2
    assert scans[0].scan_id == second
    total = rig.controller.progress()
    assert total is not None
    assert (total.scanned, total.matches, total.unique_links) == (24, 24, 12)
    assert len(rig.controller.links()) == 12


def test_concurrency_stays_within_the_limit(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(delay=0.005)
    amazon.concurrency = 3
    make_rig(60, amazon).scan()
    assert amazon.most_running == 3


def test_empty_input_is_refused(make_rig: MakeRig) -> None:
    with pytest.raises(ValueError, match="Enter an eBay store"):
        make_rig().controller.start(["  "])


def test_image_mode_uses_the_picture_and_nothing_else(make_rig: MakeRig) -> None:
    listings = [make_listing(i, image_urls=(str(i),), gtins=("1",)) for i in range(10)]
    shop = FakeStore(listings)
    amazon = FakeAmazon(capabilities=(CAP_IDENTIFIER, CAP_KEYWORD, CAP_IMAGE))
    rig = make_rig(shop=shop, amazon=amazon)
    (scan_id,) = rig.controller.start(["shop"], mode=SearchMode.IMAGE)
    assert rig.finish().matches == 10
    assert sorted(amazon.calls) == [f"image:{i}" for i in range(10)]
    assert not any(c.startswith("enrich") for c in shop.calls)
    (summary,) = rig.controller.scans()
    assert (summary.scan_id, summary.mode) == (scan_id, SearchMode.IMAGE)


# --------------------------------------------------------------------------- pause, stop, resume


def test_pause_and_resume(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(hold_after=100)
    rig = make_rig(300, amazon)
    rig.controller.start(["shop.html"])
    rig.wait(lambda p: p.scanned > 20)
    rig.controller.pause()
    rig.finish(ScanState.PAUSED)
    amazon.release()
    time.sleep(0.4)  # calls in flight may still land
    before = len(amazon.calls)
    time.sleep(0.4)
    assert len(amazon.calls) == before
    paused = rig.controller.progress()
    assert paused is not None and paused.state is ScanState.PAUSED
    assert 20 < paused.scanned < 300
    rig.controller.resume()
    end = rig.finish()
    assert end.scanned == end.matches == 300
    assert len(amazon.calls) == 300


def test_stop_keeps_results_and_can_be_resumed(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(hold_after=100)
    rig = make_rig(300, amazon)
    scan_id, waiting = rig.controller.start(["a.html", "b.html"])
    rig.wait(lambda p: p.scanned > 20)
    rig.controller.stop()
    stopped = rig.wait(lambda p: p.scan_id == scan_id and p.state is ScanState.STOPPED)
    assert 20 < stopped.scanned < 300
    states = {s.scan_id: s.progress.state for s in rig.controller.scans()}
    assert states == {scan_id: ScanState.STOPPED, waiting: ScanState.STOPPED}

    amazon.release()
    rig.controller.resume([scan_id])
    end = rig.finish()
    assert (end.scan_id, end.scanned, end.matches) == (scan_id, 300, 300)
    # Only what was in flight at the stop is asked again.
    assert len(amazon.calls) <= 300 + 2 * amazon.concurrency


def test_stopping_a_paused_scan(make_rig: MakeRig) -> None:
    rig = make_rig(300, FakeAmazon(hold_after=100))
    rig.controller.start(["shop.html"])
    rig.wait(lambda p: p.scanned > 5)
    rig.controller.pause()
    rig.finish(ScanState.PAUSED)
    rig.controller.stop()
    rig.finish(ScanState.STOPPED)


def test_closing_the_app_makes_the_scan_resumable(tmp_path: Path) -> None:
    path = tmp_path / "app.db"
    shop = FakeStore([make_listing(i) for i in range(300)])
    rig = Rig(Store(path), shop, FakeAmazon(hold_after=100))
    (scan_id,) = rig.controller.start(["shop.html"])
    rig.wait(lambda p: p.scanned > 20)
    started = time.monotonic()
    rig.controller.shutdown()
    assert time.monotonic() - started < 4  # after 5 s the app would no longer wait
    assert rig.matcher.closed

    again = Rig(Store(path), shop, FakeAmazon())
    (summary,) = again.controller.scans()
    assert summary.progress.state is ScanState.INTERRUPTED
    done_before = summary.progress.scanned
    assert done_before > 20
    again.controller.resume([scan_id])
    assert again.finish().matches == 300
    assert again.amazon is not None
    assert len(again.amazon.calls) <= 300 - done_before
    again.controller.shutdown()


def test_discovery_continues_where_it_stopped(make_rig: MakeRig) -> None:
    listings = [make_listing(i) for i in range(100)]
    shop = FakeStore(listings, hook=once("page:50", ProviderUnavailable("offline")))
    rig = make_rig(shop=shop)
    _, end = rig.scan()
    assert (end.discovered, end.coverage_complete) == (100, True)
    pages = [c for c in shop.calls if c.startswith("page")]
    assert pages == [f"page:{n}" for n in (0, 10, 20, 30, 40, 50, 50, 60, 70, 80, 90)]


# --------------------------------------------------------------------------- provider trouble


def test_rate_limit_is_waited_out(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(hook=once(CAP_KEYWORD, RateLimited(0.3)))
    rig = make_rig(20, amazon)
    started = time.monotonic()
    _, end = rig.scan()
    assert end.matches == 20
    assert time.monotonic() - started >= 0.3
    assert len(amazon.calls) == 21


def test_rate_limit_holds_every_request_back(make_rig: MakeRig) -> None:
    times: list[float] = []

    def hook(what: str) -> Exception | None:
        times.append(time.monotonic())
        return RateLimited(0.5) if len(times) == 5 else None

    rig = make_rig(40, FakeAmazon(hook=hook))
    rig.scan()
    gap = [t for t in times if times[4] + 0.05 < t < times[4] + 0.45]
    assert gap == []


def test_lost_connection_recovers(make_rig: MakeRig) -> None:
    offline, noticed = threading.Event(), threading.Event()

    def hook(what: str) -> Exception | None:
        if not offline.is_set():
            return None
        noticed.set()
        return ProviderUnavailable("No connection")

    amazon = FakeAmazon(hook=hook, hold_after=100)
    rig = make_rig(400, amazon)
    rig.controller.start(["shop.html"])
    rig.wait(lambda p: p.scanned > 20)
    offline.set()
    amazon.release()
    assert noticed.wait(5)
    time.sleep(0.1)
    offline.clear()
    end = rig.finish()
    assert (end.matches, end.errors, end.unsearched) == (400, 0, 0)


def test_long_outage_ends_the_search_not_the_scan(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(hook=lambda what: ProviderUnavailable("No connection"))
    _, end = make_rig(20, amazon).scan()
    assert (end.state, end.scanned, end.unsearched) == (ScanState.COMPLETED, 0, 20)
    assert end.issue is Issue.OFFLINE


def test_block_is_left_alone_and_the_scan_continues_later(make_rig: MakeRig) -> None:
    times: list[float] = []
    amazon = FakeAmazon()

    def hook(what: str) -> Exception | None:
        times.append(time.monotonic())
        return Blocked("Amazon", retry_after=1.0) if len(times) in (11, 12) else None

    amazon.hook = hook
    amazon.concurrency = 1
    rig = make_rig(60, amazon)
    rig.controller.start(["shop"])
    waiting = rig.wait(lambda p: p.state is ScanState.WAITING and p.scanned > 0)
    assert waiting.issue is Issue.BLOCKED
    assert waiting.message == "Amazon asks for a CAPTCHA or refuses access."
    assert waiting.resumes_at is not None and waiting.eta_seconds is None
    assert waiting.scanned == 10
    asked = rig.controller.progress()
    assert asked is not None
    assert (asked.state, asked.issue) == (ScanState.WAITING, Issue.BLOCKED)
    assert asked.resumes_at is not None
    end = rig.finish()
    assert (end.scanned, end.matches, end.unsearched, end.issue) == (60, 60, 0, None)
    assert len(times) == 62
    assert times[11] - times[10] >= 1.0  # nobody knocks in between
    assert times[12] - times[11] >= 2.0  # and the second pause is longer


def test_user_can_end_the_wait(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(hook=once(CAP_KEYWORD, Blocked("Amazon", retry_after=3600)))
    rig = make_rig(30, amazon)
    (scan_id,) = rig.controller.start(["shop"])
    rig.wait(lambda p: p.state is ScanState.WAITING)
    rig.controller.resume([scan_id])
    assert rig.finish().matches == 30


def test_one_blocked_site_does_not_stop_the_other(make_rig: MakeRig, store: Store) -> None:
    """Pictures are blocked; whatever keywords can settle is settled meanwhile."""
    listings = [make_listing(i, image_urls=(str(i),)) for i in range(100)]
    lens = FakeAmazon(capabilities=(CAP_IMAGE,), hook=lambda what: Blocked("Google"))
    lens.name = "lens"
    amazon = FakeAmazon(known=60)
    rig = make_rig(shop=FakeStore(listings[::-1]), amazon=amazon, more=[lens])
    (scan_id,) = rig.controller.start(["shop"])
    waiting = rig.wait(lambda p: p.state is ScanState.WAITING and p.second_look == 40)
    assert (waiting.matches, waiting.scanned, waiting.unsearched) == (60, 100, 0)
    assert len(lens.calls) <= lens.concurrency
    lens.hook = None
    rig.controller.resume([scan_id])
    end = rig.finish()
    assert (end.matches, end.scanned, end.second_look) == (100, 100, 0)
    assert len(amazon.calls) == 100  # the first answers were remembered


def test_picture_confirms_a_product_that_the_text_search_had_found() -> None:
    old = Candidate("B000000001", "Long title", gtins=("4006381333931",), source="amazon_search")
    seen = Candidate("B000000001", "Long ...", ("https://x/1.jpg",), by_picture=True)
    other = Candidate("B000000002", "Other", by_picture=True)
    known = {old.asin: old}
    news = _news(known, [seen, other])
    assert news == {
        old.asin: replace(old, image_urls=seen.image_urls, by_picture=True),
        other.asin: other,
    }
    assert _news({**known, **news}, [seen, other]) == {}


def test_store_blocked_during_discovery(make_rig: MakeRig) -> None:
    listings = [make_listing(i, enriched=True) for i in range(30)]
    shop = FakeStore(listings, hook=once("page:20", Blocked("eBay", retry_after=1.5)))
    rig = make_rig(shop=shop)
    rig.controller.start(["shop"])
    waiting = rig.wait(lambda p: p.state is ScanState.WAITING and p.scanned == 20)
    assert waiting.discovered == 20
    assert rig.finish().matches == 30


def test_hanging_request_is_given_up(make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sourcefinder.engine.scan._CALL_TIMEOUT", 0.1)

    class Hanging(FakeAmazon):
        async def by_keywords(self, query: str, limit: int = 10):
            if query.endswith(" 3") and len(self.calls) < 10:
                self.calls.append(query)
                await asyncio.sleep(3600)
            return await super().by_keywords(query, limit)

    _, end = make_rig(20, Hanging()).scan()
    assert end.matches == 20


@pytest.mark.parametrize(
    ("error", "issue"),
    [
        (QuotaExceeded("Free quota used up"), Issue.QUOTA),
        (QuotaExceeded("Used up", datetime.now(UTC) + timedelta(days=9)), Issue.QUOTA),
        (RateLimited(3 * 86400), Issue.RATE_LIMITED),
        (AuthError("Key refused"), Issue.AUTH),
    ],
)
def test_quota_leaves_the_rest_open_and_retry_continues(
    make_rig: MakeRig, error: Exception, issue: Issue
) -> None:
    amazon = FakeAmazon()
    amazon.concurrency = 1
    amazon.hook = lambda what: error if len(amazon.calls) > 10 else None
    rig = make_rig(50, amazon)
    scan_id, end = rig.scan()
    assert end.state is ScanState.COMPLETED
    assert (end.scanned, end.matches, end.unsearched) == (10, 10, 40)
    assert end.issue is issue
    assert str(error) in end.message
    assert len(amazon.calls) <= 10 + amazon.concurrency  # asked once, not 40 times
    assert rig.controller.result_count(ResultQuery(view=ResultView.OPEN)) == 40

    # The user settles two by hand; a retry searches only the others.
    first, second = rig.controller.results(ResultQuery(view=ResultView.OPEN), 0, 2)
    rig.controller.assign(first.listing_id, "https://www.amazon.de/x/dp/B08N5WRWNW?tag=y")
    rig.controller.skip(second.listing_id)
    amazon.hook = None
    amazon.calls.clear()
    assert rig.controller.retry_failed(scan_id) == 38
    end = rig.finish()
    assert (end.scanned, end.matches, end.unsearched) == (50, 49, 0)
    assert len(amazon.calls) == 38


def test_unsearched_listings_are_searched_in_the_next_scan(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(hook=lambda what: QuotaExceeded())
    rig = make_rig(10, amazon)
    rig.scan()
    amazon.hook = None
    _, end = rig.scan()
    assert end.matches == 10


def test_own_search_limit(make_rig: MakeRig) -> None:
    config = AppConfig()
    config = replace(config, search=replace(config.search, searches_per_scan_limit=7))
    rig = make_rig(30, config=config)
    scan_id, end = rig.scan()
    assert end.issue is Issue.QUOTA
    assert rig.amazon is not None
    assert end.matches == len(rig.amazon.calls) == 7
    # The limit counts the whole scan, not each run of it.
    rig.amazon.calls.clear()
    rig.controller.retry_failed(scan_id)
    assert rig.finish().matches == end.matches
    assert rig.amazon.calls == []


def test_without_a_search_provider_everything_stays_open(make_rig: MakeRig) -> None:
    rig = make_rig(10, no_amazon=True)
    _, end = rig.scan()
    assert (end.state, end.unsearched, end.issue) == (
        ScanState.COMPLETED,
        10,
        Issue.NOT_CONFIGURED,
    )


def test_broken_answer_costs_one_listing_not_the_scan(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(
        hook=lambda what: InvalidResponse("Garbage") if what.endswith(" 3") else None
    )
    config = AppConfig()
    rig = make_rig(
        10, amazon, config=replace(config, engine=replace(config.engine, max_attempts=2))
    )
    scan_id, end = rig.scan()
    assert (end.matches, end.errors) == (9, 1)
    (row,) = rig.controller.results(ResultQuery(view=ResultView.ERROR))
    assert (row.listing_id, row.error) == ("id-3", "Garbage")
    amazon.hook = None
    assert rig.controller.retry_failed(scan_id) == 1
    assert rig.finish().matches == 10


def test_a_request_that_always_fails_does_not_block_the_rest(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(
        delay=0.002,
        hook=lambda what: ProviderUnavailable("HTTP 500") if what.endswith(" 3") else None,
    )
    _, end = make_rig(100, amazon).scan()
    assert (end.matches, end.errors) == (99, 1)


def test_an_error_page_is_tried_again_at_the_end(make_rig: MakeRig) -> None:
    """Products behind an error page do not hold up the others, and get one more try."""
    asked: list[str] = []

    def hook(what: str) -> Exception | None:
        number = what.rsplit(" ", 1)[-1]
        asked.append(number)
        passing = number == "3" and asked.count("3") <= 4
        return PageFailed("HTTP 503") if passing or number == "5" else None

    _, end = make_rig(60, FakeAmazon(delay=0.002, hook=hook)).scan()
    assert (end.scanned, end.matches, end.errors, end.unsearched) == (60, 59, 1, 0)
    assert (asked.count("3"), asked.count("5")) == (5, 6)


def test_an_error_page_in_the_shop_list_does_not_end_the_scan(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scan_module, "_LIST_PAUSE", 0.01)
    failures = [7]

    def hook(what: str) -> Exception | None:
        if what == "page:20" and failures[0]:
            failures[0] -= 1
            return PageFailed("HTTP 503")
        return None

    listings = [make_listing(n) for n in range(60)]
    _, end = make_rig(shop=FakeStore(listings, hook=hook)).scan()
    assert (end.state, end.scanned, end.coverage_complete) == (ScanState.COMPLETED, 60, True)


def test_crashing_matcher_costs_only_the_bad_product(make_rig: MakeRig) -> None:
    def fail(jobs: Sequence[MatchJob]) -> None:
        if any(j.listing.listing_id == "id-7" for j in jobs):
            raise MemoryError("GPU")

    _, end = make_rig(40, matcher=FakeMatcher(fail)).scan()
    assert (end.matches, end.errors) == (39, 1)


@pytest.mark.parametrize(
    ("error", "issue"),
    [
        (SellerNotFound("No such file"), Issue.INVALID_STORE),
        (InvalidResponse("Not a store page"), Issue.UNKNOWN),
    ],
)
def test_unreadable_input_fails_the_scan(make_rig: MakeRig, error: Exception, issue: Issue) -> None:
    rig = make_rig(shop=FakeStore([], hook=lambda what: error))
    _, end = rig.scan()
    assert (end.state, end.issue, end.message) == (ScanState.FAILED, issue, str(error))


def test_listing_source_that_needs_the_user_pauses_the_scan(make_rig: MakeRig) -> None:
    shop = FakeStore(
        [make_listing(i) for i in range(30)], hook=once("page:10", AuthError("Expired"))
    )
    rig = make_rig(shop=shop)
    rig.controller.start(["shop.html"])
    paused = rig.finish(ScanState.PAUSED)
    assert (paused.issue, paused.message) == (Issue.AUTH, "Expired")
    rig.controller.resume()
    assert rig.finish().matches == 30


# --------------------------------------------------------------------------- saving work


def test_second_scan_of_an_unchanged_store_asks_nothing(make_rig: MakeRig) -> None:
    rig = make_rig(30, FakeAmazon(known=20))
    rig.scan()
    assert rig.amazon is not None
    rig.amazon.calls.clear()
    _, end = rig.scan()
    assert (end.scanned, end.matches) == (30, 20)
    assert rig.amazon.calls == []
    rig.shop.listings[0] = make_listing(0, brand="Changed")
    rig.scan()
    assert len(rig.amazon.calls) <= 1  # the listing is matched anew; its search is cached


def test_expired_provider_data_is_not_reused(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(max_age=0)
    rig = make_rig(5, amazon)
    rig.scan()
    rig.shop.listings = [make_listing(i, brand="Changed") for i in range(5)]
    amazon.calls.clear()
    rig.scan()
    assert len(amazon.calls) == 5


def test_usage_is_recorded(make_rig: MakeRig) -> None:
    rig = make_rig(30)
    rig.scan()
    usage = {u.provider: u.requests for u in rig.controller.usage()}
    assert usage["amazon"] == 30


# --------------------------------------------------------------------------- user decisions


def test_decisions_change_the_links(make_rig: MakeRig) -> None:
    rig = make_rig(3, FakeAmazon(known=2))
    scan_id, _ = rig.scan()
    controller = rig.controller
    controller.reject("id-0", asin(0))
    controller.assign("id-2", "B08N5WRWNW")
    assert set(controller.links()) == {
        f"https://www.amazon.de/dp/{asin(1)}",
        "https://www.amazon.de/dp/B08N5WRWNW",
    }
    detail = controller.detail(scan_id, "id-2")
    assert detail is not None
    assert (detail.row.decision, detail.row.status) == (Decision.APPROVED, MatchStatus.NOT_FOUND)
    with pytest.raises(ValueError, match="not a link to a product"):
        controller.assign("id-2", "https://www.amazon.com/dp/B08N5WRWNW")


def test_active_scans_cannot_be_removed(make_rig: MakeRig) -> None:
    rig = make_rig(300, FakeAmazon(hold_after=10))
    (scan_id,) = rig.controller.start(["shop.html"])
    rig.wait(lambda p: p.scanned > 0)
    with pytest.raises(ValueError, match="Stop the scan"):
        rig.controller.remove(scan_id)
    rig.controller.stop()
    rig.finish(ScanState.STOPPED)
    rig.controller.remove(scan_id)
    assert rig.controller.scans() == []


def test_a_failing_subscriber_does_not_hurt_the_scan(make_rig: MakeRig) -> None:
    rig = make_rig(20)

    def broken(_: object) -> None:
        raise RuntimeError("window is gone")

    unsubscribe = rig.controller.subscribe(broken)
    _, end = rig.scan()
    assert end.matches == 20
    unsubscribe()
    unsubscribe()


def test_a_browser_that_is_lost_comes_back_by_itself(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sourcefinder.engine.gate._RESTART_PAUSE", 0.05)
    amazon = FakeAmazon()
    amazon.hook = lambda _: NotConfigured("No browser") if 10 < len(amazon.calls) < 16 else None
    _, end = make_rig(50, amazon).scan()
    assert (end.scanned, end.matches, end.unsearched) == (50, 50, 0)


def test_the_question_of_every_site_is_shown(make_rig: MakeRig) -> None:
    """One site's trouble must not hide that another one waits for the user."""
    listings = [make_listing(i, image_urls=(str(i),)) for i in range(4)]
    lens = FakeAmazon(
        capabilities=(CAP_IMAGE,), hook=lambda what: Blocked("Google", "Google asks.")
    )
    lens.name = "lens"
    shop = FakeStore(
        listings,
        hook=lambda what: (
            Blocked("eBay", "eBay refuses.", asks=False) if what.startswith("enrich") else None
        ),
    )
    rig = make_rig(shop=shop, amazon=FakeAmazon(known=0), more=[lens])
    (scan_id,) = rig.controller.start(["shop"])
    waiting = rig.wait(lambda p: p.state is ScanState.WAITING and "eBay" in p.message)
    assert waiting.issue is Issue.BLOCKED  # Google's, because the user can answer it
    assert waiting.message == "Google asks. eBay refuses."
    assert (waiting.scanned, waiting.second_look) == (4, 4)
    rig.controller.stop()
    assert rig.finish(ScanState.STOPPED).scan_id == scan_id
