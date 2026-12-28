"""A shop that is too large for one search, on the invented sites of ``test_browser_scan``.

eBay shows at most 10,000 results per search, so such a shop is read in price ranges. Here every
range has two short pages.
"""

from __future__ import annotations

import re
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from test_browser_scan import (
    LocalBrowser,
    NoPictures,
    Sites,
    amazon_page,
    browser_path,
    gtin,
    item_page,
    title,
)

from sourcefinder.config import AppConfig
from sourcefinder.db import Store
from sourcefinder.engine import Components, Controller
from sourcefinder.identifiers import normalize_gtin
from sourcefinder.matching import create_matcher
from sourcefinder.providers.amazon import AmazonSearchProvider
from sourcefinder.providers.browser import Browser
from sourcefinder.providers.ebay import EbayShopProvider
from sourcefinder.providers.lens import GoogleLensProvider

RANGES = ("0.00", "5.00", "10.00", "15.00", "20.00", "30.00", "50.00", "80.00", "150.00", "400.00")
PER_PAGE = 3
PRODUCTS = len(RANGES) * 2 * PER_PAGE


def _card(n: int) -> str:
    link = f"https://www.ebay.de/itm/{110000000000 + n}"
    return f"""<li data-listingid="{110000000000 + n}" class="s-card"><div>
    <a class="su-link" href="{link}">
    <img alt="" src="https://i.ebayimg.com/images/g/Pic{n}/s-l500.webp"></a>
    <a class="su-link" href="{link}">
    <div role="heading" class="s-card__title"><span>{title(n)}</span></div></a>
    <span class="s-card__price">EUR 19,99</span></div></li>"""


def _page(first: int, total: int, *, more: bool) -> str:
    cards = "".join(_card(n) for n in range(first, first + PER_PAGE))
    following = 'href="?_pgn=2"' if more else 'aria-disabled="true"'
    return f"""<h1 class="srp-controls__count-heading"><span class="BOLD">{total}</span>
        Ergebnisse</h1><div id="srp-river-results"><ul class="srp-results">{cards}</ul></div>
        <nav><a class="pagination__next" {following}>Weiter</a></nav>"""


class LargeShop(Sites):
    """Every product is on Amazon and has a code. ``pages`` and ``items`` say what was opened."""

    def __init__(self, delay: float = 0.0) -> None:
        super().__init__()
        self.delay = delay
        self.pages: list[tuple[str, int]] = []
        self.items: list[int] = []

    def answer(self, address: str) -> tuple[int, str]:
        time.sleep(self.delay)
        parts = urlsplit(address)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if parts.path == "/s":
            self.loads["Amazon"] += 1
            code = normalize_gtin(query["k"])
            hits = [n for n in range(PRODUCTS) if normalize_gtin(gtin(n)) == code]
            return 200, amazon_page(hits)
        if parts.path.startswith("/itm/"):
            number = int(re.sub(r"\D", "", parts.path)) - 110000000000
            self.items.append(number)
            return 200, item_page(number)
        if "_ssn" not in query:
            return 404, ""
        low, page = query.get("_udlo"), int(query.get("_pgn", 1))
        self.pages.append((low or "all", page))
        if low is None:
            return 200, _page(0, 11_000, more=True)
        first = (RANGES.index(low) * 2 + page - 1) * PER_PAGE
        return 200, _page(first, 2 * PER_PAGE, more=page == 1)


def create_controller(database: Path, sites: Sites) -> Controller:
    shared: list[Browser] = []

    def pages() -> Browser:
        if not shared:
            shared.append(
                LocalBrowser(
                    {"eBay": 0.0, "Amazon": 0.0, "Google": 0.0},
                    profile=database.with_name("profile"),
                    executable=browser_path(),
                    headless=True,
                )
            )
        return shared[0]

    config = AppConfig()
    return Controller(
        Store(database),
        replace(config, search=replace(config.search, use_lens=False)),  # there is no Google here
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
