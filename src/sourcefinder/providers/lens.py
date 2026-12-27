"""Amazon.de products in the results of Google's reverse image search (Google Lens).

The address of the eBay picture goes to Lens, and every link to an Amazon.de product on the
result page becomes a candidate. The picture itself is not uploaded.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import urlencode

from ..config import AppConfig
from ..interfaces import CAP_IMAGE
from ..models import Candidate, DataPolicy, Usage
from . import browser
from .browser import GOOGLE, Browser
from .html import Node, parse
from .manual import asin_from_link
from .text import squeeze

MAX_RESULTS = 10
#: Any outside link: then the results are there, whether or not Amazon is among them.
_READY = "a[href^='http']:not([href*='google.'])"
_SITE = re.compile(r"\s*[:|\-–]\s*Amazon\.de\b.*$|^\s*Amazon\.de\s*[:|\-–]?\s*", re.IGNORECASE)
_PRICE = re.compile(r"\s*(?:\d[\d.,]*\s*€|€\s*\d[\d.,]*|EUR\s*\d[\d.,]*)\*?.*$")


def read_results(html: str, source: str) -> list[Candidate]:
    found: dict[str, Candidate] = {}
    for link in parse(html).root.walk():
        asin = asin_from_link(link.get("href")) if link.tag == "a" else None
        if asin is None:
            continue
        title = _title(link)
        picture = next(
            (n.get("src") for n in link.walk() if n.tag == "img" and _is_picture(n.get("src"))), ""
        )
        known = found.get(asin)
        if known and len(known.title) >= len(title):
            continue
        found[asin] = Candidate(
            asin=asin,
            title=title,
            image_urls=(picture,) if picture else (),
            source=source,
        )
    # Without a title nothing could be compared.
    return [c for c in found.values() if c.title][:MAX_RESULTS]


def _is_picture(url: str) -> bool:
    return url.startswith("https://") and "favicon" not in url


def _title(link: Node) -> str:
    texts = [squeeze(link.get("aria-label")), squeeze(link.get("title"))]
    texts += [n.text() for n in link.walk() if n.get("role") == "heading" or n.tag == "h3"]
    texts += [squeeze(n.get("alt")) for n in link.walk() if n.tag == "img"]
    title = max((_SITE.sub("", t) for t in texts), key=len, default="")
    if len(title) < 8:
        title = _SITE.sub("", link.text())
    return _PRICE.sub("", title).strip()


class GoogleLensProvider:
    name = "google_lens"
    capabilities = frozenset({CAP_IMAGE})
    identifier_batch_size = 1
    #: One page loads at a time. The second call waits in line, so there is no gap.
    concurrency = 2

    def __init__(
        self, config: AppConfig, pages: Browser | None = None, base: str = "https://lens.google.com"
    ) -> None:
        self._pages = pages or browser.acquire(config)
        self._base = base
        self._requests = 0

    async def by_image(self, image_url: str) -> list[Candidate]:
        if not image_url.startswith("https://"):
            return []
        self._requests += 1
        query = urlencode({"url": image_url, "hl": "de"})
        page = await self._pages.load(GOOGLE, f"{self._base}/uploadbyurl?{query}", _READY)
        return read_results(page.html, self.name)

    async def by_identifiers(self, codes: Sequence[str]) -> list[Candidate]:
        raise NotImplementedError("Google Lens takes only pictures")

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]:
        raise NotImplementedError("Google Lens takes only pictures")

    def usage(self) -> Usage:
        return Usage(self.name, requests=self._requests)

    def policy(self) -> DataPolicy:
        return DataPolicy()

    async def aclose(self) -> None:
        await browser.release(self._pages)
