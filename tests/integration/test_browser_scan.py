"""The real route on invented pages: a real browser, all three sites, one server on this computer.

Shows that shop pages, item pages, Amazon search and Google Lens work together through the
engine, including a CAPTCHA in the middle. The real sites are never contacted, so it says
nothing about how they answer.
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from sourcefinder.config import AppConfig
from sourcefinder.db import Store
from sourcefinder.engine import Components, Controller
from sourcefinder.identifiers import normalize_gtin
from sourcefinder.matching import create_matcher
from sourcefinder.models import Issue, ScanProgress, ScanState, SearchMode
from sourcefinder.providers.amazon import AmazonSearchProvider
from sourcefinder.providers.browser import Browser
from sourcefinder.providers.ebay import EbayShopProvider
from sourcefinder.providers.lens import GoogleLensProvider


def browser_path() -> str | None:
    """A Chromium for tests on Linux. On Windows the installed Edge is used."""
    if sys.platform == "win32":
        return None
    folder = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    found = glob.glob(f"{folder}/chromium-*/chrome-linux*/chrome")
    return found[0] if found else "/usr/bin/google-chrome"


pytestmark = pytest.mark.skipif(
    sys.platform != "win32" and not Path(browser_path() or "").exists(),
    reason="no browser installed",
)

COUNT = 12
ON_AMAZON = range(10)  # the last two products are not there
SECOND = 50  # first product number of the other store, whose last two are missing as well


def title(n: int) -> str:
    return f"Nordwick Thermobecher NW-{700 + n} Edelstahl 450 ml Schwarz"


def asin(n: int) -> str:
    return f"B0TEST{n:04d}"


def gtin(n: int) -> str:
    body = f"952{n:09d}"
    return body + str(-sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(body)) % 10)


def is_on_amazon(n: int) -> bool:
    return n % SECOND in ON_AMAZON


def shop_page(first: int = 0) -> str:
    cards = "".join(
        f"""<li data-listingid="{110000000000 + n}" class="s-card"><div>
        <a class="su-link" href="https://www.ebay.de/itm/{110000000000 + n}">
        <img alt="" src="https://i.ebayimg.com/images/g/Pic{n}/s-l500.webp"></a>
        <a class="su-link" href="https://www.ebay.de/itm/{110000000000 + n}">
        <div role="heading" class="s-card__title"><span>{title(n)}</span></div></a>
        <span class="s-card__price">EUR 19,99</span></div></li>"""
        for n in range(first, first + COUNT)
    )
    return f"""<h1 class="srp-controls__count-heading"><span class="BOLD">{COUNT}</span>
        Ergebnisse</h1><div id="srp-river-results"><ul class="srp-results">{cards}</ul></div>
        <nav><a class="pagination__next" aria-disabled="true">Weiter</a></nav>"""


def item_page(n: int) -> str:
    product = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": title(n),
        "gtin13": gtin(n),
        "brand": {"@type": "Brand", "name": "Nordwick"},
    }
    data = json.dumps(product)
    return f'<script type="application/ld+json">{data}</script><h1>{title(n)}</h1>'


def amazon_page(numbers: list[int]) -> str:
    if not numbers:
        return '<div class="s-no-outline"><span>Keine Ergebnisse für deine Suche</span></div>'
    return '<div class="s-main">' + "".join(
        f"""<div data-asin="{asin(n)}" data-component-type="s-search-result">
        <h2><span>{title(n)}</span></h2></div>"""
        for n in numbers
    )


def lens_page(n: int) -> str:
    link = f"https://www.amazon.de/x/dp/{asin(n)}?th=1" if is_on_amazon(n) else "https://obi.de/1"
    return f'<div id="search"><a href="{link}"><div role="heading">{title(n)}</div></a></div>'


class Sites:
    """eBay, Amazon and Google in one small web server."""

    def __init__(self) -> None:
        self.loads: Counter[str] = Counter()
        self.block: Callable[[str], bool] = lambda site: False
        sites = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                status, body = sites.answer(self.path)
                data = f"<html><body>{body}</body></html>".encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_: object) -> None: ...

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, address: str) -> tuple[int, str]:
        parts = urlsplit(address)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if parts.path == "/s":
            self.loads["Amazon"] += 1
            if self.block("Amazon"):
                return 200, "<h4>Geben Sie die angezeigten Zeichen im Bild ein:</h4>"
            text = query["k"]
            known = [*ON_AMAZON, *(SECOND + n for n in ON_AMAZON)]
            return 200, amazon_page(
                [
                    n
                    for n in known
                    if normalize_gtin(text) == normalize_gtin(gtin(n))
                    or (n % 2 == 0 and f"NW-{700 + n}" in text)
                ]
            )
        if parts.path == "/uploadbyurl":
            self.loads["Google"] += 1
            if self.block("Google"):
                return 429, "Unser System hat ungewöhnlichen Datenverkehr festgestellt."
            number = int(query["url"].split("/Pic")[1].split("/")[0])
            return 200, lens_page(number)
        if parts.path.startswith("/itm/"):
            self.loads["item"] += 1
            return 200, item_page(int(parts.path.split("/")[2]) - 110000000000)
        if "_ssn" in query:
            self.loads["shop"] += 1
            return 200, shop_page(SECOND if query["_ssn"] == "second_shop" else 0)
        return 404, ""


class LocalBrowser(Browser):
    """Pictures on the invented pages have real addresses. Tests stay on this computer."""

    async def _start(self) -> None:
        await super()._start()
        assert self._context is not None
        await self._context.route(
            re.compile(r"^(?!http://127\.0\.0\.1)"), lambda route: route.abort()
        )


class NoPictures:
    async def fetch(self, url: str) -> bytes | None:
        return None

    async def aclose(self) -> None: ...


@pytest.fixture(autouse=True)
def short_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sourcefinder.providers.browser._PASSES_BY_ITSELF", 0.3)


@pytest.fixture
def sites() -> Iterator[Sites]:
    sites = Sites()
    yield sites
    sites.server.shutdown()
    sites.server.server_close()


@pytest.fixture
def controller(tmp_path: Path, sites: Sites) -> Iterator[Controller]:
    shared: list[Browser] = []

    def pages() -> Browser:
        if not shared:
            shared.append(
                LocalBrowser(
                    {"eBay": 0.0, "Amazon": 0.0, "Google": 0.0},
                    profile=tmp_path / "profile",
                    executable=browser_path(),
                    headless=True,
                )
            )
        return shared[0]

    controller = Controller(
        Store(tmp_path / "scan.db"),
        AppConfig(),
        Components(
            lambda source, config: EbayShopProvider(config, pages(), sites.base),
            lambda source, config: [
                AmazonSearchProvider(config, pages(), sites.base),
                GoogleLensProvider(config, pages(), sites.base),
            ],
            lambda source, config: create_matcher(config, NoPictures()),
            lambda config: [],
        ),
    )
    yield controller
    controller.shutdown()


def wait(controller: Controller, condition: Callable[[ScanProgress], bool]) -> ScanProgress:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        progress = controller.progress()
        if progress is not None and condition(progress):
            return progress
        time.sleep(0.05)
    raise AssertionError(f"Timed out: {controller.progress()}")


def finished(progress: ScanProgress) -> bool:
    return not progress.state.is_active


def expected_links() -> set[str]:
    return {f"https://www.amazon.de/dp/{asin(n)}" for n in ON_AMAZON}


def test_text_first(controller: Controller, sites: Sites, tmp_path: Path) -> None:
    controller.start(["nordwick_shop"])
    end = wait(controller, finished)
    assert (end.state, end.scanned, end.errors, end.unsearched) == (
        ScanState.COMPLETED,
        COUNT,
        0,
        0,
    )
    controller.export(tmp_path / "links.csv")
    assert set((tmp_path / "links.csv").read_text("utf-8").split()) == expected_links()
    # Every title once, and one broader search for the seven that have no match then. These get a
    # second look: their page and its code, or their picture, whatever comes first.
    assert (sites.loads["shop"], sites.loads["Amazon"]) == (1, COUNT + 7 + sites.loads["item"])
    assert 2 <= sites.loads["item"] <= 7 and 2 <= sites.loads["Google"] <= 7


def test_image_search(controller: Controller, sites: Sites) -> None:
    controller.start(["nordwick_shop"], mode=SearchMode.IMAGE)
    end = wait(controller, finished)
    assert (end.state, end.scanned) == (ScanState.COMPLETED, COUNT)
    assert sites.loads == {"shop": 1, "Google": COUNT}
    found = set(controller.links())
    uncertain = end.review
    assert found <= expected_links()
    assert len(found) + uncertain == len(ON_AMAZON)


def test_error_pages_do_not_stop_a_scan(
    controller: Controller,
    sites: Sites,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every sixth page of Amazon and eBay fails, the shop's list first of all."""
    monkeypatch.setattr("sourcefinder.providers.browser._REST_AFTER_ERROR", 0.05)
    monkeypatch.setattr("sourcefinder.engine.gate._MAX_BACKOFF", 0.05)
    answer, asked = sites.answer, Counter[str]()

    def sometimes(address: str) -> tuple[int, str]:
        site = (
            "Amazon" if address.startswith("/s?") else "Google" if "upload" in address else "eBay"
        )
        asked[site] += 1
        if site != "Google" and asked[site] % 6 == 1:
            return 503, "<h1>Tut uns leid! Ein Fehler ist aufgetreten.</h1>"
        return answer(address)

    monkeypatch.setattr(sites, "answer", sometimes)
    seen: list[ScanState] = []
    caplog.set_level("INFO")
    controller.start(["nordwick_shop"])
    end = wait(controller, lambda p: bool(seen.append(p.state)) or finished(p))
    assert (end.scanned, end.errors, end.unsearched) == (COUNT, 0, 0)
    assert set(controller.links()) == expected_links()
    assert ScanState.WAITING not in seen
    assert "Amazon: list, error page (HTTP 503" in caplog.text  # and loaded again


def test_captcha_in_the_middle(controller: Controller, sites: Sites) -> None:
    sites.block = lambda site: sites.loads["Amazon"] == 5
    controller.start(["nordwick_shop"])
    waiting = wait(controller, lambda p: p.state is ScanState.WAITING)
    assert waiting.issue is Issue.BLOCKED and waiting.message.startswith("Amazon")
    assert waiting.resumes_at is not None
    # Pages that were under way in the other tabs may still arrive. Then it is left alone.
    before = sites.loads["Amazon"]
    assert before <= 5 + 4 * 3  # there are no pauses here, so each tab may start a few more
    time.sleep(1)
    assert sites.loads["Amazon"] == before
    controller.resume()  # the user has answered the question
    end = wait(controller, finished)
    assert (end.scanned, end.unsearched) == (COUNT, 0)
    assert set(controller.links()) == expected_links()


def test_two_stores_overnight(
    sites: Sites, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each store starts and closes the browser, with one profile, while Google is blocked."""
    started: list[Browser] = []

    def start(delays: dict[str, float], **_: object) -> Browser:
        started.append(
            LocalBrowser(
                dict.fromkeys(delays, 0.0),
                profile=tmp_path / "profile",
                executable=browser_path(),
                headless=True,
            )
        )
        return started[-1]

    monkeypatch.setattr("sourcefinder.providers.browser.Browser", start)
    monkeypatch.setattr("sourcefinder.engine.scan._PATIENCE", 0.0)
    controller = Controller(
        Store(tmp_path / "scan.db"),
        AppConfig(),
        Components(
            lambda source, config: EbayShopProvider(config, base=sites.base),
            lambda source, config: [
                AmazonSearchProvider(config, base=sites.base),
                GoogleLensProvider(config, base=sites.base),
            ],
            lambda source, config: create_matcher(config, NoPictures()),
            lambda config: [],
        ),
        tmp_path / "csv",
    )
    try:
        sites.block = lambda site: site == "Google"
        ids = controller.start(["nordwick_shop", "second_shop"])
        # All products of both stores have a result by then, and the unsettled ones of the store
        # that runs have had their page read.
        wait(controller, lambda p: p.state is ScanState.WAITING and p.second_look <= 7 + 2)
        both = controller.progress(ids)
        assert both is not None and both.scanned == 2 * COUNT
        assert sites.loads["Google"] <= 2  # one page in each tab
        assert sites.loads["shop"] == 2
        assert sites.loads["Amazon"] <= 2 * (COUNT + 7) + sites.loads["item"] + 2
        assert len(started) >= 2

        sites.block = lambda site: False
        controller.resume()
        end = wait(controller, finished)
        assert (end.scanned, end.matches, end.unsearched) == (2 * COUNT, 20, 0)
        assert sites.loads["Google"] <= 2 + 2 * 7
        report = controller.queue_report()
        assert report is not None and report.finished_at is not None and report.path is not None
        assert report.scan_ids == tuple(ids)
        links = Path(report.path).read_text("utf-8").split()
        assert sorted(links) == sorted(
            f"https://www.amazon.de/dp/{asin(n + first)}"
            for first in (0, SECOND)
            for n in range(10)
        )
    finally:
        controller.shutdown()
