"""Products on Amazon.de, found with its own search in the browser that the app controls."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from urllib.parse import urlencode

from ..config import AppConfig
from ..identifiers import normalize_asin
from ..interfaces import CAP_IDENTIFIER, CAP_KEYWORD, InvalidResponse
from ..models import Candidate, DataPolicy, Usage
from . import browser
from .browser import AMAZON, Browser
from .html import Node, parse
from .text import squeeze

MAX_QUERY = 200
#: A code belongs to one product, rarely to a few. More results mean Amazon is guessing.
MAX_PER_CODE = 3

_READY = "[data-component-type='s-search-result'], .s-no-outline, [data-cel-widget*='MAIN-TOP']"
_NOTHING = re.compile(
    r"keine (?:such)?ergebnisse f(?:ü|ue)r|no results for|ergab keine treffer", re.IGNORECASE
)
_SPONSORED = re.compile(r"^(?:gesponserte anzeige|sponsored ad)\s*[–\-:]\s*", re.IGNORECASE)
_SPONSORED_LABEL = re.compile(r"\b(?:gesponsert|sponsored)\b", re.IGNORECASE)
_IMAGE_SIZE = re.compile(r"\._[^/]+_(?=\.\w+$)")


def read_results(html: str, source: str, *, adverts_too: bool = True) -> list[Candidate]:
    """Products of a result page in Amazon's order, advertisements last or not at all."""
    root = parse(html).root
    organic: dict[str, Candidate] = {}
    adverts: dict[str, Candidate] = {}
    cards = [n for n in root.walk() if n.get("data-component-type") == "s-search-result"]
    for card in cards:
        asin = normalize_asin(card.get("data-asin"))
        if asin is None:
            continue
        title, advert = _title(card)
        if not title:
            continue
        picture = card.find(lambda n: n.tag == "img" and "s-image" in n.get("class").split())
        url = picture.get("src") if picture else ""
        candidate = Candidate(
            asin=asin,
            title=title,
            image_urls=(_IMAGE_SIZE.sub("", url),) if url.startswith("https://") else (),
            source=source,
        )
        (adverts if advert else organic).setdefault(asin, candidate)
    if not cards or _NOTHING.search(_messages(root)):
        # Below "no results" Amazon shows products for a different, shorter search.
        if cards or _NOTHING.search(root.text()):
            return []
        raise InvalidResponse(
            "Amazon's result page could not be read. Amazon may have changed its pages."
        )
    if not adverts_too:
        return list(organic.values())
    return [*organic.values(), *(c for a, c in adverts.items() if a not in organic)]


def _messages(root: Node) -> str:
    """Text of the result page outside the products."""
    parts = []
    stack: list[Node] = [root]
    while stack:
        node = stack.pop()
        if node.get("data-component-type") == "s-search-result":
            continue
        parts += [c for c in node.children if isinstance(c, str)]
        stack.extend(c for c in reversed(node.children) if isinstance(c, Node))
    return squeeze(" ".join(parts))


def _title(card: Node) -> tuple[str, bool]:
    headings = [n for n in card.walk() if n.tag == "h2"]
    texts = [squeeze(h.get("aria-label")) or h.text() for h in headings]
    title = max(texts, key=len, default="")
    cleaned = _SPONSORED.sub("", title)
    advert = cleaned != title or any(
        n.has_class("sponsored") or _SPONSORED_LABEL.fullmatch(n.text())
        for n in card.walk()
        if n.tag == "span"
    )
    # Clothing and some other categories show the brand in a heading of its own.
    brand = next((t for t in texts if t and t != title and len(t) < 40), "")
    if brand and brand.lower() not in cleaned.lower():
        cleaned = f"{brand} {cleaned}"
    return cleaned, advert


class AmazonSearchProvider:
    name = "amazon_search"
    capabilities = frozenset({CAP_IDENTIFIER, CAP_KEYWORD})
    identifier_batch_size = 1
    #: One page loads at a time. The second call waits in line, so there is no gap.
    concurrency = 2

    def __init__(
        self, config: AppConfig, pages: Browser | None = None, base: str = "https://www.amazon.de"
    ) -> None:
        self._pages = pages or browser.acquire(config)
        self._base = base
        self._requests = 0

    async def _search(self, query: str, *, adverts_too: bool = True) -> list[Candidate]:
        self._requests += 1
        url = f"{self._base}/s?{urlencode({'k': query})}"
        page = await self._pages.load(AMAZON, url, _READY)
        return read_results(page.html, self.name, adverts_too=adverts_too)

    async def by_identifiers(self, codes: Sequence[str]) -> list[Candidate]:
        """Products Amazon returns for a code. The code is not confirmed by the product itself."""
        found: list[Candidate] = []
        for code in codes:
            # An advertisement says nothing about the code.
            results = await self._search(code.lstrip("0").zfill(12), adverts_too=False)
            if len(results) <= MAX_PER_CODE:
                found += [replace(c, gtins=(code,)) for c in results]
        return found

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]:
        query = squeeze(query)[:MAX_QUERY]
        return (await self._search(query))[: max(0, limit)] if query else []

    async def by_image(self, image_url: str) -> list[Candidate]:
        raise NotImplementedError("Amazon search takes no pictures")

    def usage(self) -> Usage:
        return Usage(self.name, requests=self._requests)

    def policy(self) -> DataPolicy:
        return DataPolicy()

    async def aclose(self) -> None:
        await browser.release(self._pages)
