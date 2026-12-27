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

from sourcefinder.config import AppConfig
from sourcefinder.interfaces import (
    Blocked,
    CandidateProvider,
    InvalidResponse,
    ListingProvider,
    ProviderUnavailable,
    SellerNotFound,
)
from sourcefinder.models import PartitionStatus
from sourcefinder.providers import ebay
from sourcefinder.providers.amazon import AmazonSearchProvider
from sourcefinder.providers.browser import Browser, looks_blocked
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
    """A tiny web server. ``answer(path, query)`` returns HTML or (status, HTML)."""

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
            status, body = result if isinstance(result, tuple) else (200, result)
        data = body.encode()
        writer.write(
            f"HTTP/1.1 {status} X\r\nContent-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
            + data
        )
        await writer.drain()
        writer.close()


@pytest.fixture
async def pages(tmp_path):
    browser = Browser({}, profile=tmp_path / "Profil ü", executable=_executable(), headless=True)
    browser._delays = {"eBay": 0.0, "Amazon": 0.0, "Google": 0.0}
    await browser._tab("eBay")
    # Pictures on the invented pages point to real addresses. Tests stay on this computer.
    await browser._context.route(re.compile(r"^(?!http://127\.0\.0\.1)"), lambda r: r.abort())
    yield browser
    await browser.close()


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


async def test_a_block_stops_and_nothing_is_retried(pages):
    captcha = "<h4>Geben Sie die angezeigten Zeichen im Bild ein:</h4>"
    answers = {"/captcha": captcha, "/limit": (429, "slow down"), "/ok": "<h1>Gut</h1>"}
    async with Site(lambda path, _: answers[path]) as site:
        for path in ("/captcha", "/limit"):
            with pytest.raises(Blocked, match="Amazon is asking"):
                await pages.load("Amazon", site.base + path, "h1")
        assert len(site.requests) == 2
        # Once the user has dealt with it, the same tab goes on.
        page = await pages.load("Amazon", site.base + "/ok", "h1")
        assert page.status == 200 and "Gut" in page.html


async def test_a_waiting_call_does_not_replace_the_question(pages):
    captcha = "<h4>Geben Sie die angezeigten Zeichen im Bild ein:</h4>"
    async with Site(lambda path, _: captcha if path == "/captcha" else "<h1>Gut</h1>") as site:
        results = await asyncio.gather(
            pages.load("Amazon", site.base + "/captcha", "h1"),
            pages.load("Amazon", site.base + "/next", "h1"),
            return_exceptions=True,
        )
        assert [type(r) for r in results] == [Blocked, Blocked]
        assert str(results[0]) == str(results[1])
        assert [path for path, *_ in site.requests] == ["/captcha"]
        assert "/captcha" in pages._tabs["Amazon"].url
        # A new attempt after the pause goes through.
        assert "Gut" in (await pages.load("Amazon", site.base + "/next", "h1")).html


def test_block_detection():
    assert looks_blocked(200, "https://www.google.com/sorry/index?q=x", "")
    assert looks_blocked(200, "https://www.ebay.de/splashui/captcha", "")
    assert looks_blocked(503, "https://www.amazon.de/s", "")
    assert looks_blocked(200, "https://www.amazon.de/", "Klicke hier\nWeiter shoppen")
    assert not looks_blocked(200, "https://www.amazon.de/s?k=x", "Kartenspiel Captcha " * 300)
    assert not looks_blocked(404, "https://www.ebay.de/itm/1", "Angebot beendet")


async def test_pace_and_failures(tmp_path):
    browser = Browser({"eBay": 0.6}, profile=tmp_path, executable=_executable(), headless=True)
    try:
        async with Site(lambda path, _: "<h1>x</h1>") as site:
            await asyncio.gather(
                *(browser.load("eBay", f"{site.base}/{n}", "h1") for n in range(3))
            )
            times = [t for _, _, t in site.requests]
            assert all(b - a >= 0.6 for a, b in itertools.pairwise(times))
        with pytest.raises(ProviderUnavailable):
            await browser.load("eBay", "http://127.0.0.1:9/", "h1")
    finally:
        await browser.close()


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
