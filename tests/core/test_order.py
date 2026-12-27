"""Which pages a listing costs, what waits for what, and how an answered question ends a wait."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace

import pytest
from fakes import FakeAmazon, FakeMatcher, FakeStore, Rig, asin, make_listing

from sourcefinder.config import AppConfig
from sourcefinder.db import Store
from sourcefinder.engine import scan as scan_module
from sourcefinder.engine.words import covers
from sourcefinder.identifiers import normalize_gtin
from sourcefinder.interfaces import CAP_IDENTIFIER, CAP_IMAGE, CAP_KEYWORD, Blocked
from sourcefinder.models import (
    VERSIONS,
    Candidate,
    Listing,
    MatchJob,
    MatchResult,
    MatchStatus,
    ResultQuery,
    ScanState,
)

type MakeRig = Callable[..., Rig]


def gtin(number: int) -> str:
    """The fake Amazon reads the product's number from the code without its check digit."""
    code = normalize_gtin(f"{number:012d}{_check_digit(f'{number:012d}')}")
    assert code is not None
    return code


def _check_digit(body: str) -> int:
    return -sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(body)) % 10


class Shop(FakeStore):
    """Its product pages name the EAN."""

    async def enrich(self, listings: Sequence[Listing]) -> list[Listing]:
        await self.step("page " + ",".join(x.listing_id for x in listings))
        return [
            replace(x, gtins=(gtin(int(x.listing_id.split("-")[1])),), enriched=True)
            for x in listings
        ]


class Amazon(FakeAmazon):
    """Finds products below ``by_title`` by their title, and those below ``known`` by their code."""

    def __init__(self, by_title: int, known: int, **options: object) -> None:
        super().__init__(known, (CAP_IDENTIFIER, CAP_KEYWORD), **options)  # type: ignore[arg-type]
        self.by_title = by_title

    async def by_keywords(self, query: str, limit: int = 10):  # type: ignore[no-untyped-def]
        found = await super().by_keywords(query, limit)
        return found if int(query.split()[-1]) < self.by_title else []


class ByTitleOrCode(FakeMatcher):
    def match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
        return [
            replace(r, status=MatchStatus.EXACT, candidate=j.candidates[0])
            for r, j in zip(super().match_batch(jobs), jobs, strict=True)
        ]


@pytest.fixture
def make_rig(store: Store, monkeypatch: pytest.MonkeyPatch) -> Iterator[MakeRig]:
    monkeypatch.setattr(scan_module, "_POLL", 0.02)
    monkeypatch.setattr(scan_module, "_LOOK_EVERY", 0.02)
    rigs: list[Rig] = []

    def make(
        listings: Sequence[Listing],
        amazon: FakeAmazon,
        *more: FakeAmazon,
        matcher: FakeMatcher | None = None,
    ) -> Rig:
        rigs.append(Rig(store, Shop(listings), amazon, matcher or ByTitleOrCode(), more=more))
        rigs[-1].shop.enrich_batch_size = 1
        return rigs[-1]

    yield make
    for rig in rigs:
        for script in (rig.shop, rig.amazon):
            script.release()
        rig.controller.shutdown()


def pictures(count: int) -> list[Listing]:
    return [make_listing(n, image_urls=(str(n),)) for n in range(count)]


def lens(**options: object) -> FakeAmazon:
    provider = FakeAmazon(capabilities=(CAP_IMAGE,), **options)  # type: ignore[arg-type]
    provider.name = "lens"
    return provider


def test_the_product_page_is_opened_only_if_the_title_is_not_enough(make_rig: MakeRig) -> None:
    rig = make_rig([make_listing(n) for n in range(10)], Amazon(by_title=7, known=9))
    _, end = rig.scan()
    assert (end.matches, end.scanned) == (9, 10)
    assert sorted(c for c in rig.shop.calls if c.startswith("page id")) == [
        "page id-7",
        "page id-8",
        "page id-9",
    ]
    asked = [c.split(":")[0] for c in rig.amazon.calls]  # type: ignore[union-attr]
    assert asked.count("keyword") == 10  # the same words are not asked twice


class Words(ByTitleOrCode):
    """Queries as the real matcher builds them: all words, brand and part number, fewer words."""

    def queries(self, listing: Listing) -> list[str]:
        words = f"{listing.brand} {listing.title}" if listing.brand else listing.title
        part = [f"{listing.brand} {listing.mpn}"] if listing.mpn else []
        return [words, *part, listing.title.split()[0]]


@pytest.mark.parametrize(
    ("details", "known", "asked"),
    [
        # Amazon had nothing: fewer words, unless the page has told something new.
        ({}, 0, ["Product 1", "Product"]),
        ({"brand": "Acme", "mpn": "X1"}, 0, ["Product 1", "Acme X1"]),
        # Amazon had other products. The same words would bring them again.
        ({}, 9, ["Product 1"]),
        ({"brand": "Acme"}, 9, ["Product 1", "Acme Product 1"]),
    ],
)
def test_a_second_search_needs_a_reason(
    make_rig: MakeRig, details: dict[str, str], known: int, asked: list[str]
) -> None:
    class Amazon(FakeAmazon):
        async def by_keywords(self, query: str, limit: int = 10):  # type: ignore[no-untyped-def]
            self.calls.append(query)
            return await FakeAmazon(known).by_keywords("Product 1", limit)

    class Nothing(Words):
        def match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
            return [MatchResult(j.listing.listing_id, MatchStatus.NOT_FOUND) for j in jobs]

    rig = make_rig([make_listing(1)], amazon := Amazon(known), matcher=Nothing())

    async def enrich(listings: Sequence[Listing]) -> list[Listing]:
        return [replace(x, enriched=True, **details) for x in listings]  # type: ignore[arg-type]

    rig.shop.enrich = enrich  # type: ignore[method-assign]
    rig.scan()
    assert amazon.calls == asked


class ShowsAll(FakeAmazon):
    """Every result page has all products of the shop, as with a shop that sells one brand."""

    async def by_keywords(self, query: str, limit: int = 10):  # type: ignore[no-untyped-def]
        await super().by_keywords(query, limit)
        return [
            Candidate(asin(n), f"Acme Lampe Modell {n}", image_urls=(f"https://x/{n}",))
            for n in range(self.known)
        ]


def test_products_on_a_page_that_is_already_loaded_need_no_other(make_rig: MakeRig) -> None:
    listings = [replace(make_listing(n), title=f"Acme Lampe Modell {n}") for n in range(40)]
    rig = make_rig(listings, amazon := ShowsAll(known=38, delay=0.05), matcher=FakeMatcher())
    _, end = rig.scan()
    assert end.matches == 38
    # Those that waited for their turn did without. The last two are really not there.
    assert len(amazon.calls) <= 2 * amazon.concurrency + 2
    assert {"keyword:Acme Lampe Modell 38", "keyword:Acme Lampe Modell 39"} <= set(amazon.calls)

    # A scan that searches everything again uses only pages of its own.
    amazon.calls.clear()
    rig.controller.start(["shop"], full=True)
    assert rig.finish().matches == 38
    assert 3 <= len(amazon.calls) <= 2 * amazon.concurrency + 2


@pytest.mark.parametrize(
    ("title", "words", "enough"),
    [
        ("Bosch GSR 12V-15 Akkuschrauber für Holz", "bosch gsr 12v 15 akkuschrauber", True),
        ("Bosch GSR 18V-15 Akkuschrauber für Holz", "bosch gsr 12v 15 akkuschrauber", False),
        ("Schreibtischlampe LED dimmbar Schwarz", "schreibtisch lampe led dimmbar", True),
        ("Tischlampe LED dimmbar Schwarz", "schreibtisch lampe led dimmbar usb", False),
        ("Acme Lampe", "acme lampe", False),  # two words say too little
    ],
)
def test_nearly_all_words_and_every_number(title: str, words: str, enough: bool) -> None:
    assert covers(title, words.split()) is enough


def test_several_versions_need_the_page_first(make_rig: MakeRig) -> None:
    listings = [
        make_listing(0, attributes={VERSIONS: "ja"}),
        make_listing(1, variation_id="77"),
        make_listing(2),
    ]
    rig = make_rig(listings, Amazon(by_title=9, known=9))
    rig.scan()
    opened = [c for c in rig.shop.calls if c.startswith("page id")]
    assert sorted(opened) == ["page id-0", "page id-1"]


def test_the_picture_search_does_not_hold_up_the_others(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Far more products wait for Google than are searched at the same time."""
    google = lens(hold_after=0)
    amazon = Amazon(by_title=0, known=0)
    amazon.by_title, amazon.known = 300, 300
    listings = [make_listing(n + 200, image_urls=(str(n + 200),)) for n in range(200)]
    rig = make_rig(listings, amazon, google)
    (scan_id,) = rig.controller.start(["shop"])
    waiting = rig.wait(lambda p: p.matches == 100 and p.unsearched == 100)
    assert (waiting.state, waiting.scanned) == (ScanState.RUNNING, 100)
    # What the product pages said is on disk already.
    row = next(
        r
        for r in rig.controller.results(ResultQuery((scan_id,)), 0, 1000)
        if r.status is MatchStatus.NOT_FOUND
    )
    detail = rig.controller.detail(scan_id, row.listing_id)
    assert detail is not None and detail.listing.enriched

    # Closing now costs neither pages nor searches.
    rig.controller.stop()
    rig.finish(ScanState.STOPPED)
    google.release()
    pages, searches = len(rig.shop.calls), len(amazon.calls)
    rig.controller.resume([scan_id])
    end = rig.finish()
    assert (end.scanned, end.matches, end.unsearched) == (200, 200, 0)
    assert [c for c in rig.shop.calls[pages:] if c.startswith("page id")] == []
    assert len(amazon.calls) == searches


def test_blocked_product_pages_do_not_stop_the_search(make_rig: MakeRig) -> None:
    rig = make_rig(pictures(20), Amazon(by_title=15, known=20), lens())
    blocked = True

    def hook(what: str) -> Exception | None:
        return Blocked("eBay") if blocked and what.startswith("page id") else None

    rig.shop.hook = hook
    rig.controller.start(["shop"])
    # Five would have needed the page. Google finds them, but they are looked at again.
    rig.wait(lambda p: p.matches == 20)
    blocked = False
    rig.controller.resume()
    end = rig.finish()
    assert (end.scanned, end.matches, end.unsearched) == (20, 20, 0)


def test_the_scan_goes_on_once_the_question_is_answered(make_rig: MakeRig) -> None:
    amazon = Amazon(by_title=21, known=21)
    rig = make_rig([make_listing(n) for n in range(1, 21)], amazon)
    solved, looks = False, 0

    async def answered() -> bool:
        nonlocal looks
        looks += 1
        return solved

    amazon.hook = lambda _: (
        None if solved else Blocked("Amazon", "Please answer", answered=answered)
    )
    rig.controller.start(["shop"])
    waiting = rig.wait(lambda p: p.state is ScanState.WAITING)
    assert waiting.resumes_at is not None
    asked = len(amazon.calls)
    time.sleep(0.2)
    assert looks > 1 and len(amazon.calls) == asked  # looking does not ask the site
    solved = True
    end = rig.finish()  # nobody has pressed Resume
    assert (end.matches, end.unsearched) == (20, 0)
    assert not any(c.startswith("page id") for c in rig.shop.calls)


def test_time_left_follows_the_slowest_site(make_rig: MakeRig) -> None:
    """Two sites work side by side, each with its own number of pages and its own pace."""
    rig = make_rig(pictures(1), Amazon(1, 1), lens())
    rig.scan()
    run = _finished_run(rig)
    counts = replace(run.counts, discovered=1000, scanned=300, unsearched=100)
    run._text_done, run._to_pictures = 400, 160
    run._discovery_done = True
    usage = {"store": 200, "amazon": 600, "lens": 60}
    for gate in run._all_gates:
        name = gate.name
        run._used_before[name] = gate.provider.usage().requests - usage[name]
    run._pages = 0
    run._paces["store"].seconds = 1.0  # 600 * 0.5 pages: 300 s
    run._paces["amazon"].seconds = 1.0  # 600 * 1.5 pages: 900 s
    run._paces["lens"].seconds = 5.0  # (600 * 0.4 + 100) pages: 1700 s
    assert run._eta(counts) == pytest.approx(1700)
    run._paces["lens"].seconds = 1.0
    assert run._eta(counts) == pytest.approx(900)
    run._paces["amazon"].seconds = None
    assert run._eta(counts) is None


def test_a_pause_does_not_count_as_a_slow_pace(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    monkeypatch.setattr(scan_module.time, "monotonic", lambda: now)
    pace = scan_module._Pace()
    for requests in range(11):
        pace.measure(requests)
        now += 2.0
    assert pace.seconds == pytest.approx(2.0)
    pace.interrupt()
    now += 1000
    pace.measure(11)
    now += 10
    pace.measure(21)
    assert pace.seconds == pytest.approx(1.0)


def _finished_run(rig: Rig):  # type: ignore[no-untyped-def]
    """A run that is not started, with the counts of the rig's last scan."""
    scan_id = rig.controller.scans()[0].scan_id
    run = scan_module.ScanRun(
        rig.store,
        scan_id,
        AppConfig(),
        rig.shop,
        [rig.amazon, lens()],  # type: ignore[list-item]
        rig.matcher,
        lambda _: None,
    )
    run.counts = rig.store.counts([scan_id])  # type: ignore[attr-defined]
    return run


def test_google_gets_no_queue_of_products_that_only_wait_for_amazon(make_rig: MakeRig) -> None:
    """While Amazon is blocked, the slow picture search takes only as many as keep it busy."""
    amazon = Amazon(by_title=300, known=300)
    blocks = [Blocked("Amazon", retry_after=2.0)]
    amazon.hook = lambda what: blocks.pop() if blocks else None
    google = lens(delay=0.2)
    rig = make_rig(pictures(300), amazon, google)
    _, end = rig.scan()
    assert (end.matches, end.unsearched) == (300, 0)
    # Busy until Amazon was back, but no backlog after that.
    assert 0 < len(google.calls) <= 2.0 / 0.2 * google.concurrency + 10


class Hides(FakeAmazon):
    """Google Lens with two results that have to be opened. The first one is a wrong product."""

    left: dict[str, int]

    async def by_image(self, image_url: str) -> list[Candidate]:
        await super().by_image(image_url)
        self.left.setdefault(image_url, 2)
        return []

    def unopened(self, image_url: str) -> bool:
        return self.left.get(image_url, 0) > 0

    async def more_by_image(self, image_url: str) -> list[Candidate]:
        await self.step(f"open:{image_url}")
        self.left[image_url] -= 1
        number = int(image_url) + 100 * self.left[image_url]
        return [Candidate(asin(number), f"Product {number}")]


def test_hidden_results_are_opened_one_by_one_through_amazons_gate(make_rig: MakeRig) -> None:
    google = Hides(capabilities=(CAP_IMAGE,))
    google.name, google.left = "lens", {}
    blocked = Blocked("Amazon", retry_after=0.3)
    google.hook = lambda what: (
        blocked if what == "open:1" and google.calls.count(what) == 1 else None
    )
    rig = make_rig(pictures(3)[1:], Amazon(by_title=0, known=0), google, matcher=FakeMatcher())
    _, end = rig.scan()
    assert end.matches == 2
    # Amazon's block costs no second page of Google, and Google itself does not count as blocked.
    assert sorted(google.calls) == ["image:1", "image:2", *["open:1"] * 3, *["open:2"] * 2]
