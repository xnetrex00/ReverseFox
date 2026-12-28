"""Hours of scanning invented sites with a real browser.

    python tests/load/browser_soak.py HOURS REPORT_FOLDER

The pauses are short, so that a few hours load as many pages as days of a real scan. The pages are
as heavy as real ones. Now and then a site answers with an error page or a question, and the user
closes the browser window. The real sites are never contacted.
"""

from __future__ import annotations

import csv
import logging
import random
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).parents[1] / "integration"))

from test_browser_scan import (
    COUNT,
    LocalBrowser,
    NoPictures,
    Sites,
    amazon_page,
    asin,
    browser_path,
    item_page,
    lens_page,
    shop_page,
)

from sourcefinder.config import AppConfig
from sourcefinder.db import Store
from sourcefinder.engine import Components, Controller
from sourcefinder.identifiers import normalize_gtin
from sourcefinder.matching import create_matcher
from sourcefinder.models import ScanState
from sourcefinder.providers.amazon import AmazonSearchProvider
from sourcefinder.providers.ebay import EbayShopProvider
from sourcefinder.providers.lens import GoogleLensProvider

PAUSE = 0.25
#: About 1 MB, as a result page of Amazon.
FILLER = "".join(
    f'<div class="a{n}"><span title="{n}">{"Lorem ipsum dolor sit amet " * 4}</span></div>'
    for n in range(6000)
)


class Shops(Sites):
    """Store ``shop_<k>`` has the products ``k * COUNT`` and following. Every fifth is missing."""

    def __init__(self) -> None:
        super().__init__()
        self.random = random.Random(1)
        self.captcha_until = 0.0

    def answer(self, address: str) -> tuple[int, str]:
        chance = self.random.random()
        if chance < 0.01:
            return 503, "<h1>Tut uns leid! Ein Fehler ist aufgetreten.</h1>"
        status, body = self._answer(address)
        return status, body + FILLER

    def _answer(self, address: str) -> tuple[int, str]:
        parts = urlsplit(address)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if parts.path == "/s":
            self.loads["Amazon"] += 1
            if time.monotonic() < self.captcha_until:
                return 200, "<h4>Geben Sie die angezeigten Zeichen im Bild ein:</h4>"
            words = query["k"]
            if match := re.search(r"NW-(\d+)", words):
                number = int(match[1]) - 700
                # Half of the products are only found by their code or picture.
                return 200, amazon_page([number] if number % 5 and number % 2 else [])
            if code := normalize_gtin(words):
                number = int(code[-10:-1])
                return 200, amazon_page([number] if number % 5 and number % 4 else [])
            return 200, amazon_page([])
        if parts.path == "/uploadbyurl":
            self.loads["Google"] += 1
            number = int(query["url"].split("/Pic")[1].split("/")[0])
            page = lens_page(number)
            return 200, page if number % 5 else page.replace("www.amazon.de", "obi.de")
        if parts.path.startswith("/itm/"):
            self.loads["item"] += 1
            return 200, item_page(int(parts.path.split("/")[2]) - 110000000000)
        if "_ssn" in query:
            self.loads["shop"] += 1
            return 200, shop_page(int(query["_ssn"].removeprefix("shop_")) * COUNT)
        return 404, ""


def memory() -> dict[str, tuple[int, float]]:
    """Processes and their private memory in MB: this one, the browser, Playwright's helper."""
    import psutil

    found = {"python": (0, 0.0), "browser": (0, 0.0), "node": (0, 0.0)}
    me = psutil.Process()
    for process in [me, *me.children(recursive=True)]:
        try:
            name, info = process.name().lower(), process.memory_full_info()
        except psutil.Error:
            continue
        kind = "node" if "node" in name else "python" if process == me else "browser"
        count, total = found[kind]
        found[kind] = count + 1, total + getattr(info, "private", info.uss) / 1e6
    return found


def close_browser() -> None:
    """As if the user had closed the window: only the browser of this run, not others."""
    import psutil

    for process in psutil.Process().children(recursive=True):
        try:
            if "node" not in process.name().lower():
                process.kill()
        except psutil.Error:
            continue


def main(hours: float, report: Path) -> int:
    report.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=report / "browser_soak.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    sites, folder = Shops(), Path(tempfile.mkdtemp())
    shared: list[LocalBrowser] = []
    lock = threading.Lock()

    def pages() -> LocalBrowser:
        with lock:
            if not shared:
                shared.append(
                    LocalBrowser(
                        dict.fromkeys(("eBay", "Amazon", "Google"), PAUSE),
                        profile=folder / "profile",
                        executable=browser_path(),
                        headless=sys.platform != "win32",
                    )
                )
            return shared[0]

    controller = Controller(
        Store(folder / "soak.db"),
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
    start = time.monotonic()
    end, shop, stuck, wrong = start + hours * 3600, 0, 0, 0
    next_look = next_question = next_close = 0.0
    problems: list[str] = []
    with open(report / "browser_soak.csv", "w", newline="") as file:
        table = csv.writer(file)
        table.writerow(
            [
                "minutes",
                "stores",
                "pages",
                "python_mb",
                "browser_mb",
                "browsers",
                "node_mb",
                "state",
            ]
        )
        while time.monotonic() < end:
            shop += 1
            number = shop % 800 + 1  # there are no more ASINs
            (scan,) = controller.start([f"shop_{number}"], full=shop >= 800)
            began = time.monotonic()
            while (p := controller.progress([scan])) is None or p.state.is_active:
                time.sleep(0.2)
                now = time.monotonic()
                if now >= next_look:
                    next_look = now + 60
                    used, total = memory(), sum(sites.loads.values())
                    row = [
                        round((now - start) / 60),
                        shop,
                        total,
                        round(used["python"][1]),
                        round(used["browser"][1]),
                        used["browser"][0],
                        round(used["node"][1]),
                        p.state.value if p else "",
                    ]
                    table.writerow(row)
                    file.flush()
                    if row[0] % 10 == 0:
                        print(*row, flush=True)
                if now - start > next_question + 900:  # a question every 15 minutes
                    next_question = now - start
                    sites.captcha_until = now + 20
                if now - start > next_close + 2400:  # the window is closed every 40 minutes
                    next_close = now - start
                    logging.info("The browser is closed now")
                    close_browser()
                if p and p.state is ScanState.WAITING and now > sites.captcha_until:
                    controller.resume()  # the user has answered
                if now - began > 1200:
                    problems.append(f"shop_{shop} not finished after 20 minutes: {p}")
                    stuck += 1
                    controller.stop()
                    began = now
            first = number * COUNT
            expected = {asin(n) for n in range(first, first + COUNT)}
            found = {link.rsplit("/", 1)[1] for link in controller.links([scan])}
            if found - expected:
                wrong += 1
                problems.append(f"shop_{shop}: wrong links {sorted(found - expected)[:3]}")
            if p.state is not ScanState.COMPLETED or p.scanned != COUNT or p.errors:
                problems.append(f"shop_{shop}: {p}")
    began = time.monotonic()
    controller.shutdown()
    print(f"Closed after {time.monotonic() - began:.1f} s")
    print(f"{shop} stores, {dict(sites.loads)} pages, {stuck} stuck, {wrong} with wrong links")
    print("\n".join(problems[:40]) or "No problems")
    (report / "problems.txt").write_text("\n".join(problems) + "\n", "utf-8")
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main(float(sys.argv[1]), Path(sys.argv[2])))
