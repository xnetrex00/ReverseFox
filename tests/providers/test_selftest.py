"""The self-test, with the demo shop and with invented pages in place of the browser."""

import csv
import importlib.util
import threading
import zipfile
from pathlib import Path

import pytest

from sourcefinder import matching
from sourcefinder.config import AppConfig
from sourcefinder.interfaces import Blocked
from sourcefinder.models import SearchMode
from sourcefinder.providers import browser, selftest
from sourcefinder.providers.browser import AMAZON, EBAY, GOOGLE, LoadedPage
from sourcefinder.providers.demo import DemoImageFetcher

_spec = importlib.util.spec_from_file_location(
    "shop_pages", Path(__file__).with_name("shop_pages.py")
)
html = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(html)

SHOP = "https://www.ebay.de/sch/i.html?_ssn=demo_shop"


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path))
    return tmp_path


class FakeBrowser:
    """Answers with invented pages. ``limits`` says after how many pages a site blocks."""

    def __init__(self, limits, answers=None):
        self.limits, self.answers = limits, answers or {}
        self.loads = {EBAY: 0, AMAZON: 0, GOOGLE: 0}
        self.observer = None

    async def load(self, site, url, ready, *, grows=False):
        self.loads[site] += 1
        blocked = self.loads[site] > self.limits.get(site, 1000)
        page = LoadedPage(url, 200, "captcha" if blocked else self._page(site, url))
        self.observer(site, page, blocked)
        if blocked:
            raise Blocked(site)
        return page

    def _page(self, site, url):
        if site in self.answers:
            return self.answers[site]
        if site == EBAY and "/itm/" not in url:
            cards = (html.card(110000000000 + n, f"Bosch GSR Nr {n}") for n in range(20))
            return html.search_page("".join(cards), total="20")
        return {EBAY: html.ITEM_PAGE, AMAZON: html.AMAZON_PAGE, GOOGLE: html.LENS_PAGE}[site]


@pytest.fixture
def fake(monkeypatch):
    def install(limits=None, answers=None):
        pages = FakeBrowser(limits or {}, answers)

        async def release(_):
            pass

        monkeypatch.setattr(browser, "acquire", lambda config: pages)
        monkeypatch.setattr(browser, "release", release)
        return pages

    create = matching.create_matcher
    monkeypatch.setattr(
        matching, "create_matcher", lambda config, fetcher=None: create(config, DemoImageFetcher())
    )
    return install


def test_demo_run_compares_both_modes(folder):
    seen = []
    report = selftest.run(
        "demo:60", AppConfig(), products=20, demo=True, progress=lambda *step: seen.append(step)
    )
    assert [m.mode for m in report.modes] == [SearchMode.IMAGE, SearchMode.CASCADE]
    for mode in report.modes:
        assert (mode.products, mode.finished, mode.errors, mode.unsearched) == (20, 20, 0, 0)
        assert mode.exact + mode.review + mode.not_found == 20
        assert mode.per_hour > 0 and sum(mode.found_by.values()) == mode.exact > 0
    assert "Image Search" in report.text and "Demo data" in report.text
    assert all(0 <= share <= 1 for _, share in seen)
    with zipfile.ZipFile(report.archive) as archive:
        assert sorted(archive.namelist()) == ["products.csv", "report.txt"]
    assert not list(report.folder.glob("test.db*"))


def test_block_is_reported_and_the_site_left_alone(fake):
    pages = fake({GOOGLE: 3})
    report = selftest.run(SHOP, AppConfig(), products=8)
    (block,) = report.blocks
    assert (block.site, block.mode, block.pages) == (GOOGLE, SearchMode.IMAGE, 4)
    assert pages.loads[GOOGLE] == 4, "nothing is asked after the block"
    image, text = report.modes
    assert (image.products, image.finished, image.unsearched) == (8, 3, 5)
    assert text.finished + text.unsearched == 8
    assert text.pages[EBAY] == 8 and text.pages[AMAZON] >= 1
    assert "Google showed a block page after 4 pages" in report.text

    with zipfile.ZipFile(report.archive) as archive:
        names = archive.namelist()
        table = archive.read("products.csv").decode("utf-8-sig").splitlines()
    assert {"pages/Google blocked 1.html", "pages/eBay shop 1.html"} <= set(names)
    assert "pages/Google search 4.html" not in names
    rows = list(csv.reader(table, delimiter=";"))
    assert len(rows) == 9 and all(len(row) == 8 for row in rows)


def test_shop_blocks_at_once(fake):
    fake({EBAY: 0})
    report = selftest.run(SHOP, AppConfig(), products=8)
    assert len(report.modes) == 1 and not report.modes[0].products
    assert report.problem == "eBay blocked access."
    assert [b.site for b in report.blocks] == [EBAY]


def test_item_pages_block_in_the_second_mode(fake):
    fake({EBAY: 3})
    image, text = selftest.run(SHOP, AppConfig(), products=8).modes
    assert image.finished == 8
    # Amazon alone has given all of them a result, but none of them is certain.
    assert (text.finished, text.review) == (8, 8)
    assert text.message.endswith("got no second look, because eBay did not let the app in.")


def test_unreadable_pages_are_kept(fake, monkeypatch):
    monkeypatch.setattr("sourcefinder.engine.scan._ANOTHER_TRY", 0.05)
    monkeypatch.setattr(selftest, "_PATIENCE", 0.2)
    fake(answers={GOOGLE: "<html><body>Neues Layout</body></html>"})
    report = selftest.run(SHOP, AppConfig(), products=2)
    names = [p.name for p in (report.folder / "pages").iterdir()]
    assert any(n.startswith(("Google nothing found", "Google unreadable")) for n in names)


def test_cancel_and_wrong_use(fake, monkeypatch):
    stop = threading.Event()
    stop.set()
    fake()
    assert selftest.run(SHOP, AppConfig(), products=2, cancel=stop).cancelled
    with pytest.raises(ValueError, match="store address"):
        selftest.run(" ", AppConfig())
    monkeypatch.setattr(browser, "in_use", lambda: True)
    with pytest.raises(ValueError, match="Stop the running scan"):
        selftest.run(SHOP, AppConfig())


def test_titles_cannot_become_formulas():
    assert selftest._plain('=HYPERLINK("x")').startswith("'=")
    assert selftest._plain("Bosch") == "Bosch"
