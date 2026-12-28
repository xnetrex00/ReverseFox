"""The controlled browser and the providers on it, against invented pages on this computer."""

import asyncio
import glob
import importlib.util
import itertools
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from sourcefinder import identifiers
from sourcefinder.config import AppConfig, BrowserConfig
from sourcefinder.interfaces import (
    Blocked,
    CandidateProvider,
    InvalidResponse,
    ListingProvider,
    NotConfigured,
    Offline,
    PageFailed,
    ProviderUnavailable,
    RateLimited,
    SellerNotFound,
)
from sourcefinder.models import PartitionStatus
from sourcefinder.providers import browser as browser_module
from sourcefinder.providers import ebay
from sourcefinder.providers.amazon import AmazonSearchProvider
from sourcefinder.providers.browser import Answer, Browser, judge
from sourcefinder.providers.ebay import EbayShopProvider, parse_shop_input
from sourcefinder.providers.lens import GoogleLensProvider

_spec = importlib.util.spec_from_file_location(
    "shop_pages", Path(__file__).with_name("shop_pages.py")
)
html = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(html)

FIRST = 110000000001


def _executable():
    """A Chromium for tests on Linux. On Windows the installed Edge is used."""
    if sys.platform == "win32":
        return None
    folder = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    found = glob.glob(f"{folder}/chromium-*/chrome-linux*/chrome")
    return found[0] if found else "/usr/bin/google-chrome"


pytestmark = pytest.mark.skipif(
    sys.platform != "win32" and not Path(_executable()).exists(), reason="no browser installed"
)


class Site:
    """A tiny web server. ``answer(path, query)`` returns HTML, (status, HTML) or (302, address)."""

    def __init__(self, answer):
        self.answer, self.requests = answer, []

    async def __aenter__(self):
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *_):
        self._server.close()

    async def _serve(self, reader, writer):
        line = (await reader.readline()).decode()
        if not line:  # browsers open spare connections
            writer.close()
            return
        while (await reader.readline()).strip():
            pass
        parts = urlsplit(line.split(" ")[1])
        status, body = 404, ""
        if parts.path != "/favicon.ico":
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            self.requests.append((parts.path, query, time.monotonic()))
            result = self.answer(parts.path, query)
            if asyncio.iscoroutine(result):
                result = await result
            status, body = result if isinstance(result, tuple) else (200, result)
        data = body.encode()
        writer.write(
            f"HTTP/1.1 {status} X\r\nContent-Type: text/html; charset=utf-8\r\n"
            f"Location: {body if status == 302 else ''}\r\n"
            f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
            + data
        )
        await writer.drain()
        writer.close()


class LocalBrowser(Browser):
    """Pictures on the invented pages point to real addresses. Tests stay on this computer."""

    async def _start(self):
        await super()._start()
        await self._context.route(re.compile(r"^(?!http://127\.0\.0\.1)"), lambda r: r.abort())


@pytest.fixture(autouse=True)
def short_grace(monkeypatch):
    monkeypatch.setattr(browser_module, "_PASSES_BY_ITSELF", 0.5)
    monkeypatch.setattr(browser_module, "_KNOCK_PAUSE", 0.05)
    pauses = dict.fromkeys(browser_module._RELOAD_PAUSES, (0.05, 0.05))
    monkeypatch.setattr(browser_module, "_RELOAD_PAUSES", pauses)


@pytest.fixture
async def pages(tmp_path):
    browser = LocalBrowser(
        {"eBay": 0.0, "Amazon": 0.0, "Google": 0.0},
        profile=tmp_path / "Profil ü",
        executable=_executable(),
        headless=True,
    )
    yield browser
    await browser.close()


def browser_module_error():
    from playwright.async_api import Error

    return Error


async def scan(provider, seller, resume=()):
    listings, parts = [], []
    async for page, part in provider.discover(seller, resume):
        listings += [item.listing_id for item in page]
        parts.append(part)
    return listings, parts


def shop(count, per_page=240):
    """A shop whose item number n costs n cents."""

    def answer(path, query):
        if path == "/str/mein-shop":
            return '<a href="https://www.ebay.de/usr/max.shop">max</a>'
        if path.startswith("/itm/"):
            return html.ITEM_PAGE if path.endswith("1") else (404, "<h1>Beendet</h1>")
        low = round(float(query.get("_udlo", 0)) * 100)
        high = round(float(query.get("_udhi", 1e9)) * 100)
        prices = range(max(1, low), min(count, high) + 1)
        number = int(query.get("_pgn", 1))
        shown = prices[(number - 1) * per_page : number * per_page]
        cards = "".join(html.card(FIRST + n, f"Artikel {n}") for n in shown)
        foot = html.pagination(number * per_page < len(prices))
        return html.search_page(cards, total=str(len(prices)), foot=foot)

    return answer


async def test_scan_a_shop(pages):
    async with Site(shop(500)) as site:
        provider = EbayShopProvider(AppConfig(), pages, site.base)
        assert isinstance(provider, ListingProvider)
        seller = await provider.resolve_seller("https://www.ebay.de/str/mein-shop")
        assert seller == "max.shop"
        listings, parts = await scan(provider, seller)
        assert len(set(listings)) == len(listings) == 500
        assert parts[-1].status is PartitionStatus.COMPLETE and parts[-1].expected == 500
        assert site.requests[1][1] == {"_ssn": "max.shop", "_ipg": "240", "LH_BIN": "1"}
        rest, _ = await scan(provider, seller, parts[:2])
        assert len(rest) == 20
        assert await scan(provider, seller, parts[-1:]) == ([], [])


async def test_large_shop_is_read_in_price_slices(pages, monkeypatch):
    monkeypatch.setattr(ebay, "RESULT_LIMIT", 300)
    async with Site(shop(1200, per_page=100)) as site:
        monkeypatch.setattr(ebay, "PAGE_SIZE", 100)
        provider = EbayShopProvider(AppConfig(), pages, site.base)
        listings, parts = await scan(provider, "max")
        assert len(set(listings)) == 1200
        last = {p.key: p for p in parts}
        assert last["all"].status is PartitionStatus.SPLIT and last["all"].expected == 1200
        assert {p.status.value for p in last.values()} == {"split", "complete"}
        # Closed right after the split: the slices are found again.
        resumed, _ = await scan(provider, "max", [last["all"]])
        assert set(resumed) == set(listings)


async def test_a_slice_that_cannot_be_cut_is_reported_as_incomplete(pages, monkeypatch):
    monkeypatch.setattr(ebay, "RESULT_LIMIT", 240)

    def same_price(path, query):
        cards = "".join(html.card(FIRST + n, f"Artikel {n}") for n in range(240))
        return html.search_page(cards, total="900", foot=html.pagination(True))

    async with Site(same_price) as site:
        provider = EbayShopProvider(AppConfig(), pages, site.base)
        part = ebay.Partition("price:5.00-5.00")
        _, parts = await scan(provider, "max", [part])
        assert parts[-1].status is PartitionStatus.TRUNCATED
        assert (parts[-1].expected, parts[-1].retrieved) == (900, 240)


async def test_shop_problems(pages):
    def answer(path, query):
        return html.search_page("", total="0") if query["_ssn"] == "leer" else "<p>Neues Layout</p>"

    async with Site(answer) as site:
        provider = EbayShopProvider(AppConfig(), pages, site.base)
        with pytest.raises(SellerNotFound):
            await scan(provider, "leer")
        with pytest.raises(InvalidResponse):
            await scan(provider, "anders")


async def test_item_details(pages):
    async with Site(shop(3)) as site:
        provider = EbayShopProvider(AppConfig(), pages, site.base)
        items = []
        async for page, _ in provider.discover("max"):
            items += page
        first, second = (
            (await provider.enrich([items[0]]))[0],
            (await provider.enrich([items[1]]))[0],
        )
        assert items[0].listing_id.endswith("2") and first == items[0]  # 404
        assert second == items[1]
        page = html.ITEM_PAGE
        assert "Bosch" in page
        one = ebay.replace(items[0], listing_id=str(FIRST))
        assert (await provider.enrich([one]))[0].gtins == ("4006381333931",)


async def test_amazon_and_lens(pages):
    def answer(path, query):
        if path == "/uploadbyurl":
            assert query["url"] == "https://i.ebayimg.com/a b.jpg"
            return html.LENS_PAGE
        return html.AMAZON_NOTHING if query["k"] == "4006381333931" else html.AMAZON_PAGE

    async with Site(answer) as site:
        amazon = AmazonSearchProvider(AppConfig(), pages, site.base)
        google = GoogleLensProvider(AppConfig(), pages, site.base)
        assert isinstance(amazon, CandidateProvider) and isinstance(google, CandidateProvider)
        assert await amazon.by_identifiers(["04006381333931"]) == []
        found = await amazon.by_identifiers(["00012345678905"])
        assert {c.gtins for c in found} == {("00012345678905",)}
        assert [c.asin for c in await amazon.by_keywords(" bosch  gsr ", limit=1)] == ["B07ABCDEF1"]
        assert site.requests[-1][1] == {"k": "bosch gsr"}
        assert await amazon.by_keywords("  ") == []
        assert len(await google.by_image("https://i.ebayimg.com/a b.jpg")) == 2
        assert await google.by_image("demo://x") == []
        assert (amazon.usage().requests, google.usage().requests) == (3, 1)


VERSIONS_SCRIPT = """<script>var data = {"parentAsin" : "B0PARENT01",
  "dimensionsDisplay" : ["Größe"], "dimensions" : ["size_name"],
  "dimensionValuesDisplayData" : {"B07ABCDEF1":["1 Stück"],"B07ABCDEF2":["2 Stück"]}};</script>"""


async def test_a_product_page_brings_all_versions(pages, monkeypatch):
    monkeypatch.setattr(identifiers, "_HOSTS", {"127.0.0.1"})  # plays Amazon.de
    product = html.AMAZON_PRODUCT_PAGE.replace("</body>", VERSIONS_SCRIPT + "</body>")

    def answer(path, query):
        if path == "/goto":
            return 302, "/dp/B07ABCDEF2"
        if path == "/dp/B0GONE0001":
            return 404, "<h1>Seite nicht gefunden</h1>"
        return product if path.startswith("/dp/") else results

    results = html.LENS_HIDDEN_PAGE.replace("https://www.google.com/goto?url=CAES4", "/nowhere")

    async with Site(answer) as site:
        amazon = AmazonSearchProvider(AppConfig(), pages, site.base)
        one, two = await amazon.by_product("B07ABCDEF1")
        assert (one.asin, one.size, one.gtins) == ("B07ABCDEF1", "1 Stück", ("4006381333931",))
        assert (two.asin, two.size, two.gtins) == ("B07ABCDEF2", "2 Stück", ())
        assert one.source == two.source == "amazon_page"
        assert await amazon.by_product("B0GONE0001") == []

        google = GoogleLensProvider(AppConfig(), pages, site.base)
        assert await google.by_image("https://i.ebayimg.com/a.jpg") == []
        found = await google.more_by_image("https://i.ebayimg.com/a.jpg")
        assert [(c.asin, c.by_picture) for c in found] == [
            ("B07ABCDEF2", True),
            ("B07ABCDEF1", True),
        ]


async def test_lens_opens_what_google_hides(pages, monkeypatch):
    monkeypatch.setattr(identifiers, "_HOSTS", {"127.0.0.1"})  # plays Amazon.de
    leads_to = {"CAES2": "/dp/B07ABCDEF1?ref=x", "CAES5": "/s?k=bosch"}

    def answer(path, query):
        if path == "/goto":
            return 302, leads_to[query["url"]]
        return html.AMAZON_PRODUCT_PAGE if path.startswith("/dp/") else lens_page

    lens_page = html.LENS_HIDDEN_PAGE.replace("https://www.google.com/goto?url=CAES4", "/nowhere")
    async with Site(answer) as site:
        google = GoogleLensProvider(AppConfig(), pages, site.base)
        picture = "https://i.ebayimg.com/a.jpg"
        assert await google.by_image(picture) == [] and google.unopened(picture)
        (product,) = await google.more_by_image(picture)
        assert (product.asin, product.brand) == ("B07ABCDEF1", "Bosch Professional")
        assert product.by_picture and product.source == "google_lens"

        def opened():
            return [query["url"] for path, query, _ in site.requests if path == "/goto"]

        assert opened() == ["CAES2"]  # the second one costs another page, so only on request
        assert await google.more_by_image(picture) == []
        # It leads to no product. The page could have been incomplete, so it is loaded once more.
        assert opened() == ["CAES2", "CAES5", "CAES5"]
        assert not google.unopened(picture) and await google.more_by_image(picture) == []
        assert (len(opened()), google.usage().requests) == (3, 1)


async def test_results_that_arrive_in_steps_are_all_read(pages):
    late = """<html><body><div id="search"><a href="https://obi.de/1">Bosch bei OBI</a></div>
    <script>setTimeout(() => document.querySelector("#search").insertAdjacentHTML("beforeend",
      '<a href="https://www.amazon.de/dp/B07ABCDEF1"><h3>Bosch GSR 12V-15</h3></a>'), 400);
    </script></body></html>"""
    async with Site(lambda path, _: late) as site:
        google = GoogleLensProvider(AppConfig(), pages, site.base)
        assert [c.asin for c in await google.by_image("https://i.ebayimg.com/a.jpg")] == [
            "B07ABCDEF1"
        ]


async def test_a_question_stops_and_nothing_is_retried(pages):
    captcha = "<h4>Geben Sie die angezeigten Zeichen im Bild ein:</h4>"
    answers = {"/captcha": captcha, "/ok": "<h1>Gut</h1>"}
    async with Site(lambda path, _: answers[path]) as site:
        with pytest.raises(Blocked, match="Amazon wants to check") as blocked:
            await pages.load("Amazon", site.base + "/captcha", "h1")
        assert blocked.value.asks and len(site.requests) == 1
        # Once the user has dealt with it, the same tab goes on.
        page = await pages.load("Amazon", site.base + "/ok", "h1")
        assert page.status == 200 and "Gut" in page.html


async def test_a_refusal_rests_and_a_second_one_rests_longer(pages, monkeypatch):
    monkeypatch.setattr(browser_module, "_REST_AFTER_REFUSAL", 0.3)
    good = [False]
    async with Site(lambda *_: "<h1>Gut</h1>" if good[0] else (429, "slow down")) as site:
        with pytest.raises(RateLimited) as refused:
            await pages.load("Amazon", site.base + "/1", "h1")
        assert refused.value.retry_after == 0.3
        with pytest.raises(Blocked, match="nothing you need to do") as blocked:
            await pages.load("Amazon", site.base + "/2", "h1")
        assert (blocked.value.asks, blocked.value.answered) == (False, None)
        first, second = (t for *_, t in site.requests)
        assert second - first >= 0.3
        assert pages._sites["Amazon"].question is None
        good[0] = True
        assert (await pages.load("Amazon", site.base + "/3", "h1")).status == 200
        assert pages._sites["Amazon"].refusals == 0


async def test_error_pages_are_not_a_block_until_they_pile_up(pages, monkeypatch):
    pause = asyncio.sleep
    monkeypatch.setattr(browser_module.asyncio, "sleep", lambda _: pause(0))
    down = {"/1", "/broken"}
    page = "<title>Fehlerseite | eBay</title><h1>Leider geht das nicht</h1>"

    def answer(path, _):
        # Chromium loads nothing at all if an error comes without a page.
        broken = (503, "<p>Dienst nicht verfügbar</p>" if path == "/1" else "")
        return page if path == "/broken" else broken if path in down else "<h1>Gut</h1>"

    async def load(path):
        pages._site("eBay").next_start = 0.0
        return await pages.load("eBay", site.base + path, "h1")

    async with Site(answer) as site:
        for _ in range(2):
            with pytest.raises(PageFailed, match="HTTP 503"):
                await load("/1")
        slow = pages._site("eBay").pace.seconds
        assert (await load("/2")).status == 200
        # One page that never works says nothing about the site.
        for _ in range(6):
            with pytest.raises(PageFailed):
                await load("/broken")
        assert (await load("/2")).status == 200
        assert pages._site("eBay").pace.seconds >= slow

        down |= {f"/{n}" for n in range(10, 13)}
        for n in range(10, 12):
            with pytest.raises(PageFailed):
                await load(f"/{n}")
        with pytest.raises(Blocked, match="only error pages") as blocked:
            await load("/12")
        assert not blocked.value.asks


@pytest.mark.parametrize("trouble", ["error", "hangs", "empty"])
async def test_a_page_in_trouble_is_loaded_again(pages, monkeypatch, trouble):
    async def answer(path, _):
        if path == "/good" or len(site.requests) > 2:
            return "<h1>Gut</h1>"
        if trouble == "hangs":
            await asyncio.sleep(2.5)
        return (503, "Service Unavailable") if trouble == "error" else "<p>Moment</p>"

    async with Site(answer) as site:
        await pages.load("eBay", site.base + "/good", "h1")
        # Not before the first page: Edge holds it back for some seconds after its start.
        monkeypatch.setattr(browser_module, "_HANG_TIMEOUT", 1.0)
        monkeypatch.setitem(browser_module._READY_TIMEOUT, "eBay", 0.3)
        at = pages._site("eBay")
        pace = at.pace.seconds
        assert "Gut" in (await pages.load("eBay", site.base + "/x", "h1")).html
        assert [path for path, *_ in site.requests] == ["/good", "/x", "/x"]
        assert (at.rescued, at.errors, at.pace.seconds) == (1, 0, pace)


async def test_pages_that_are_different_are_not_loaded_twice_for_ever(pages, monkeypatch):
    monkeypatch.setitem(browser_module._READY_TIMEOUT, "eBay", 0.1)
    async with Site(lambda *_: "<p>Neues Layout</p>") as site:
        for n in range(6):
            assert "Layout" in (await pages.load("eBay", f"{site.base}/{n}", "h1")).html
        assert len(site.requests) == 6 + browser_module._MAX_VAIN


#: What eBay may send: nothing to read, and a script that asks for the page again.
DOOR = """<h1></h1><script>document.cookie = "seen=1"; {}</script>"""


@pytest.mark.parametrize(
    ("script", "loads"), [("setTimeout(() => location.reload(), 50)", 2), ("", 2)]
)
async def test_a_closed_door_gets_time_and_one_more_try(pages, script, loads):
    async with Site(
        lambda *_: (len(site.requests) > 1 and "<h1>Gut</h1>") or (403, DOOR.format(script))
    ) as site:
        page = await pages.load("eBay", site.base + "/itm/1", "h1")
        assert (page.status, "Gut" in page.html, len(site.requests)) == (200, True, loads)


async def test_a_door_that_stays_closed_is_left_to_the_user(pages, tmp_path):
    pages._notes = tmp_path / "logs"
    opened = [False]

    def answer(path, _):
        door = "<h1></h1><p>Reference 84.12.7.1 2a02:810a:8c0:1f4:9d1:22ff:fe33:4455</p>"
        return "<h1>Gut</h1>" if opened[0] else (403, door)

    async with Site(answer) as site:
        with pytest.raises(Blocked, match=r"^eBay does not let the app in.*\(F5\)") as blocked:
            await pages.load("eBay", site.base + "/itm/1", "h1")
        assert len(site.requests) == 2 and blocked.value.asks
        assert not await blocked.value.answered()
        kept = [f.read_text("utf-8") for f in sorted((tmp_path / "logs").iterdir())]
        assert len(kept) == 2 and all("HTTP 403" in text and "Reference" in text for text in kept)
        assert not any("84.12" in text or "2a02" in text for text in kept)
        opened[0] = True
        await pages._sites["eBay"].question.tab.reload()  # what the user does
        assert await blocked.value.answered()
        assert (await pages.load("eBay", site.base + "/itm/2", "h1")).status == 200


async def test_a_clear_refusal_is_not_asked_again(pages):
    async with Site(lambda *_: (403, "<h1>Access Denied</h1>")) as site:
        with pytest.raises(RateLimited):
            await pages.load("eBay", site.base + "/itm/1", "h1")
        assert len(site.requests) == 1


async def test_the_same_block_does_not_slow_the_pace_down_twice(pages):
    async with Site(lambda *_: (403, "<h1></h1>")) as site:
        paces = []
        for n in range(3):
            with pytest.raises(Blocked):
                await pages.load("Amazon", f"{site.base}/{n}", "h1")
            paces.append(pages._site("Amazon").pace.limit)
        assert paces[0] == paces[1] == paces[2]


@pytest.mark.parametrize("trouble", ["crash", "hang"])
async def test_a_tab_that_is_lost_is_replaced(pages, monkeypatch, trouble):
    """A crashed tab never loads a page again, and one that is busy for ever answers nothing."""
    busy = "<h1>x</h1><script>setTimeout(() => { while (true) {} }, 0)</script>"
    async with Site(lambda path, _: busy if path == "/busy" else "<h1>Gut</h1>") as site:
        await pages.load("eBay", site.base + "/1", "h1")
        monkeypatch.setattr(browser_module, "_VISIT_TIMEOUT", 3.0)
        monkeypatch.setattr(browser_module, "_PULSE_TIMEOUT", 0.5)
        lost = pages._site("eBay").idle[0]
        if trouble == "crash":
            with pytest.raises(browser_module_error()):
                await lost.goto("chrome://crash", timeout=2000)
        with pytest.raises(ProviderUnavailable):
            await pages.load("eBay", site.base + "/busy", "h1")
        for n in range(3):
            assert (await pages.load("eBay", f"{site.base}/{n}", "h1")).status == 200
        assert lost not in pages._site("eBay").idle


async def test_a_tab_without_a_connection_of_its_own_is_replaced(pages):
    async with Site(lambda *_: "<h1>Gut</h1>") as site:
        await pages.load("eBay", site.base + "/1", "h1")
        (lost,) = pages._site("eBay").idle
        network = await lost.context.new_cdp_session(lost)
        await network.send("Network.enable")
        lines = {"latency": 0, "downloadThroughput": -1, "uploadThroughput": -1}
        await network.send("Network.emulateNetworkConditions", {"offline": True, **lines})
        for n in range(browser_module._FAILURES_PER_TAB):
            with pytest.raises(Offline):
                await pages.load("eBay", f"{site.base}/{n}", "h1")
        assert (await pages.load("eBay", site.base + "/2", "h1")).status == 200
        assert lost not in pages._site("eBay").idle


async def test_pages_that_fail_together_count_once(pages):
    async def answer(path, _):
        if path == "/good":
            return "<h1>x</h1>"
        await asyncio.sleep(0.3)
        return 503, "Service Unavailable"

    async with Site(answer) as site:
        await pages.load("Amazon", f"{site.base}/good", "h1")  # the first page goes alone
        loads = (pages.load("Amazon", f"{site.base}/{n}", "h1") for n in range(3))
        results = await asyncio.gather(*loads, return_exceptions=True)
    assert [type(r) for r in results] == [PageFailed] * 3
    assert pages._sites["Amazon"].errors == 1


async def test_a_waiting_call_does_not_replace_the_question(pages, monkeypatch):
    captcha = "<h4>Geben Sie die angezeigten Zeichen im Bild ein:</h4>"
    async with Site(lambda path, _: captcha if path == "/captcha" else "<h1>Gut</h1>") as site:
        monkeypatch.setitem(browser_module.LANES, "Amazon", 1)
        results = await asyncio.gather(
            pages.load("Amazon", site.base + "/captcha", "h1"),
            pages.load("Amazon", site.base + "/next", "h1"),
            return_exceptions=True,
        )
        assert [type(r) for r in results] == [Blocked, Blocked]
        assert str(results[0]) == str(results[1])
        assert [path for path, *_ in site.requests] == ["/captcha"]
        assert "/captcha" in pages._sites["Amazon"].question.tab.url
        # A new attempt after the pause goes through.
        assert "Gut" in (await pages.load("Amazon", site.base + "/next", "h1")).html


@pytest.mark.parametrize(
    ("status", "url", "text", "title", "expected"),
    [
        (200, "https://www.google.com/sorry/index?q=x", "", "", Answer.QUESTION),
        (200, "https://www.ebay.de/splashui/captcha", "", "", Answer.QUESTION),
        (200, "https://www.ebay.de/splashui/challenge?ap=1", "", "", Answer.DOOR),
        (200, "https://www.ebay.de/itm/1", "Pardon Our Interruption...", "", Answer.DOOR),
        (403, "https://www.ebay.de/sch/i.html", "", "", Answer.DOOR),
        (200, "https://www.amazon.de/", "Klicke hier\nWeiter shoppen", "", Answer.QUESTION),
        (503, "https://www.amazon.de/s", "Bitte das Captcha eingeben", "", Answer.QUESTION),
        (429, "https://www.amazon.de/s", "", "", Answer.REFUSAL),
        (200, "https://www.ebay.de/itm/1", "Access Denied", "", Answer.REFUSAL),
        (503, "https://www.amazon.de/s", "", "", Answer.ERROR),
        (200, "https://www.ebay.de/itm/1", "Hilfe " * 999, "Fehlerseite | eBay", Answer.ERROR),
        (200, "https://www.amazon.de/s", "Ein Fehler ist aufgetreten.", "", Answer.ERROR),
        (404, "https://www.ebay.de/itm/1", "Angebot beendet", "Fehlerseite | eBay", Answer.PAGE),
        (200, "https://www.amazon.de/s?k=x", "Kartenspiel Captcha " * 300, "", Answer.PAGE),
        (200, "https://www.amazon.de/s?k=captcha+spiel", "", "", Answer.PAGE),
    ],
)
def test_kinds_of_answers(status, url, text, title, expected):
    assert judge(status, url, text, title)[0] is expected


async def test_pace_and_failures(tmp_path):
    browser = Browser({"eBay": 0.6}, profile=tmp_path, executable=_executable(), headless=True)
    try:
        async with Site(lambda path, _: "<h1>x</h1>") as site:
            await asyncio.gather(
                *(browser.load("eBay", f"{site.base}/{n}", "h1") for n in range(3))
            )
            # When they arrive also depends on how busy the computer is. Without a pause they come
            # at once.
            times = [t for _, _, t in site.requests]
            assert all(b - a >= 0.3 for a, b in itertools.pairwise(times)), site.requests
        with pytest.raises(ProviderUnavailable):
            await browser.load("eBay", "http://127.0.0.1:9/", "h1")
    finally:
        await browser.close()


async def test_opening_a_tab_is_not_part_of_the_pause(tmp_path, monkeypatch):
    """A slow tab delays its own page only. The next one still comes a full pause later."""
    browser = Browser({"eBay": 0.6}, profile=tmp_path, executable=_executable(), headless=True)
    open_tab, load, slow, starts = browser._tab, browser._load, [0.4], []

    async def tab(site):
        await asyncio.sleep(slow.pop() if slow else 0)
        return await open_tab(site)

    async def note_start(*args):
        starts.append(time.monotonic())
        return await load(*args)

    monkeypatch.setattr(browser, "_tab", tab)
    monkeypatch.setattr(browser, "_load", note_start)
    try:
        async with Site(lambda path, _: "<h1>x</h1>") as site:
            await asyncio.gather(
                *(browser.load("eBay", f"{site.base}/{n}", "h1") for n in range(2))
            )
            first, second = (t for _, _, t in site.requests)
    finally:
        await browser.close()
    assert second - first >= 0.5, (starts, site.requests)


async def test_the_first_page_goes_alone(tmp_path):
    """Edge held the first pages back for 2.7 s after its start and then requested them at once."""
    browser = Browser({"eBay": 0.6}, profile=tmp_path, executable=_executable(), headless=True)
    try:
        await browser.version()
        ready = time.monotonic() + 1.5

        async def hold(route):
            await asyncio.sleep(max(0.0, ready - time.monotonic()))
            await route.continue_()

        await browser._context.route("**/*", hold)
        async with Site(lambda path, _: "<h1>x</h1>") as site:
            await asyncio.gather(
                *(browser.load("eBay", f"{site.base}/{n}", "h1") for n in range(3))
            )
            times = [t for _, _, t in site.requests]
    finally:
        await browser.close()
    assert all(b - a >= 0.5 for a, b in itertools.pairwise(times)), times


async def test_pages_of_one_site_load_side_by_side(pages):
    """A slow page does not hold up the next one, and there are never more than the tabs."""
    running = most = 0

    async def slow(path, _):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.4)
        running -= 1
        return f"<h1>{path}</h1>"

    async with Site(slow) as site:
        loaded = await asyncio.gather(
            *(pages.load("Amazon", f"{site.base}/{n}", "h1") for n in range(9))
        )
    assert [f"/{n}</h1>" in page.html for n, page in enumerate(loaded)] == [True] * 9
    assert most == browser_module.LANES["Amazon"]


async def test_the_app_notices_that_the_question_was_answered(pages):
    ask = """<h4>Geben Sie die angezeigten Zeichen im Bild ein:</h4>
        <button onclick="location.href='/s'">Los</button>"""
    async with Site(lambda path, _: (503, ask) if path == "/ask" else "<h1>Gut</h1>") as site:
        with pytest.raises(Blocked) as blocked:
            await pages.load("Amazon", site.base + "/ask", "h1")
        assert not await blocked.value.answered()
        assert len(site.requests) == 1  # looking does not ask the site
        tab = pages._sites["Amazon"].question.tab
        async with tab.expect_navigation():
            await tab.click("button")
        assert await blocked.value.answered()
        assert "Gut" in (await pages.load("Amazon", site.base + "/next", "h1")).html
        assert pages._sites["Amazon"].question is None
        assert not await blocked.value.answered()


async def test_another_block_page_is_no_answer(pages):
    ask = "<h4>Geben Sie die angezeigten Zeichen im Bild ein:</h4>"
    async with Site(lambda *_: (503, ask)) as site:
        with pytest.raises(Blocked) as blocked:
            await pages.load("Amazon", site.base + "/ask", "h1")
        await pages._sites["Amazon"].question.tab.reload()
        assert not await blocked.value.answered()


async def test_a_check_that_needs_no_answer_is_waited_for(pages):
    check = """<p>Checking your browser before you access eBay.</p>
        <script>setTimeout(() => location.href = "/itm", 100)</script>"""
    async with Site(lambda path, _: check if path == "/first" else "<h1>Gut</h1>") as site:
        page = await pages.load("eBay", site.base + "/first", "h1")
        assert (page.status, page.url) == (200, site.base + "/itm")


async def test_closing_the_window_is_survived(pages):
    async with Site(lambda path, _: "<h1>x</h1>") as site:
        await pages.load("eBay", site.base + "/1", "h1")
        await pages._context.close()
        assert (await pages.load("eBay", site.base + "/2", "h1")).status == 200


async def test_google_cookie_question_is_answered_with_no(pages):
    ask = """<button onclick="location.href='/results'">Alle ablehnen</button>
        <button>Alle akzeptieren</button>"""
    async with Site(lambda path, _: ask if path == "/start" else html.LENS_PAGE) as site:
        page = await pages.load("Google", site.base + "/start", "a[href^='https']")
        assert "B07ABCDEF1" in page.html


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("max.shop-24", ("seller", "max.shop-24")),
        (" https://www.ebay.de/usr/max.shop-24?_trksid=p1 ", ("seller", "max.shop-24")),
        ("ebay.de/usr/max", ("seller", "max")),
        ("https://www.ebay.de/sch/i.html?_nkw=&_ssn=max&_pgn=4", ("seller", "max")),
        ("https://www.ebay.de/str/maxshop/Deko/_i.html", ("shop", "maxshop")),
        ("https://www.ebay.de/itm/schoen/110000000001?x=1", ("item", "110000000001")),
    ],
)
def test_shop_input(text, expected):
    assert parse_shop_input(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "x y", "ebay.de", "https://www.ebay.com/usr/max", "https://ebay.de.evil.com/usr/max",
     "https://www.ebay.de/itm/1", "https://www.ebay.de/", "http://[bad", "https://www.ebay.de/str/%2e%2e%2fx"],
)  # fmt: skip
def test_wrong_shop_input(text):
    with pytest.raises(SellerNotFound):
        parse_shop_input(text)


def test_the_chosen_browser_is_used(tmp_path, monkeypatch):
    for folder in browser_module._PROGRAM_FOLDERS:
        monkeypatch.delenv(folder, raising=False)
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(browser_module, "_shared", None)
    monkeypatch.setattr(browser_module, "_users", 0)
    config = AppConfig(browser=BrowserConfig(program="brave"))
    with pytest.raises(NotConfigured, match="Brave is chosen in Settings, but"):
        browser_module.acquire(config)
    assert not browser_module.in_use()

    program = tmp_path / browser_module.PROGRAMS["brave"].path
    program.parent.mkdir(parents=True)
    program.touch()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert browser_module.installed() == {"brave": program}
    assert browser_module.acquire(config)._programs == ("brave",)


async def test_every_browser_has_a_profile_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path))
    # Brave is on no test computer. Which program it is does not matter for the folders.
    program = _executable() or str(browser_module.installed()["edge"])
    browser = Browser({}, executable=program, headless=True, program="brave")
    try:
        assert await browser.version()
        assert (tmp_path / "browser-brave" / "Default").exists()
        assert not (tmp_path / "browser").exists()
    finally:
        await browser.close()
