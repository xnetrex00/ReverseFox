"""Products on Amazon.de, found with its own search in the browser that the app controls."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import replace
from urllib.parse import urlencode

from ..config import AppConfig
from ..identifiers import asin_from_url, normalize_asin
from ..interfaces import CAP_IDENTIFIER, CAP_KEYWORD, CAP_PRODUCT, InvalidResponse
from ..models import VERSIONS, Candidate, DataPolicy, Usage
from . import browser
from .amazon_versions import with_versions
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
#: "Optionen: 2 Größen" below the picture. Colours do not count: the picture shows which one it is.
_SIZES = re.compile(r"\b([2-9]|\d{2,})\s+(größen|sizes|packungen|packungsgrößen)\b", re.IGNORECASE)
_IMAGE_SIZE = re.compile(r"\._[^/]+_(?=\.\w+$)")

PRODUCT_READY = "#productTitle"
#: Not the name of the search: codes on the product's own page are the product's own.
PAGE_SOURCE = "amazon_page"
#: Parts of a product page that hold names and values.
_DETAILS = re.compile(r"productOverview|productDetails|detailBullets|prodDetails", re.IGNORECASE)
_INVISIBLE = re.compile("[\u200e\u200f]")
_STORE = re.compile(
    r"^(?:besuche(?:n sie)? den |visit the )(.+?)[- ]store$|^(?:marke|brand): (.+)$", re.IGNORECASE
)
_FIELDS = {
    "brand": ("marke", "brand"),
    "mpn": ("herstellernummer", "teilenummer", "hersteller-teilenummer", "herstellerreferenz"),
    "model": ("modellnummer", "artikelmodellnummer"),
    "color": ("farbe",),
    "size": ("größe",),
}
_GTIN_NAMES = ("ean", "gtin", "upc", "isbn-13", "globale handelsidentifikationsnummer")


def read_results(html: str, source: str, *, for_code: bool = False) -> list[Candidate]:
    """Products of a result page in Amazon's order, advertisements last.

    If nothing contains all the words, Amazon shows products for some of them. They spare a second
    search. ``for_code``: such products and advertisements say nothing about a code, so without.
    """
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
        choice = card.find(
            lambda n: (
                "s-variation-options" in n.get("class")
                and _SIZES.search(f"{n.get('aria-label')} {n.text()}") is not None
            )
        )
        candidate = Candidate(
            asin=asin,
            title=title,
            image_urls=(_IMAGE_SIZE.sub("", url),) if url.startswith("https://") else (),
            attributes={VERSIONS: "Größe"} if choice else {},
            source=source,
        )
        (adverts if advert else organic).setdefault(asin, candidate)
    if not cards:
        if _NOTHING.search(root.text()):
            return []
        raise InvalidResponse(
            "Amazon's result page could not be read. Amazon may have changed its pages."
        )
    if for_code:
        return [] if _NOTHING.search(_messages(root)) else list(organic.values())
    return [*organic.values(), *(c for a, c in adverts.items() if a not in organic)]


def read_product(html: str, asin: str, source: str) -> Candidate:
    """What a product's own page says. The title is empty if the page could not be read."""
    root = parse(html).root

    def part(name: str) -> Node | None:
        return root.find(lambda n: n.get("id") == name)

    title, byline, picture = part("productTitle"), part("bylineInfo"), part("landingImage")
    details: dict[str, str] = {}
    for area in root.walk():
        if _DETAILS.search(area.get("id")):
            for name, text in _pairs(area):
                details.setdefault(name, text)
    by_name = {name.lower(): text for name, text in details.items()}

    def value(kind: str) -> str | None:
        return next((by_name[n] for n in _FIELDS[kind] if by_name.get(n)), None)

    store = _STORE.match(byline.text()) if byline else None
    url = (picture.get("data-old-hires") or picture.get("src")) if picture else ""
    return Candidate(
        asin=asin,
        title=title.text() if title else "",
        image_urls=(_IMAGE_SIZE.sub("", url),) if url.startswith("https://") else (),
        gtins=tuple(
            dict.fromkeys(
                code
                for name in _GTIN_NAMES
                for code in re.split(r"[,;/\s]+", by_name.get(name, "").replace("-", ""))
                if code.isdigit()
            )
        ),
        brand=value("brand") or (store and (store[1] or store[2])) or None,
        mpn=value("mpn"),
        model=value("model"),
        attributes=details,
        color=value("color"),
        size=value("size"),
        source=source,
    )


def read_product_page(html: str, asin: str, source: str) -> list[Candidate]:
    """The product and its other versions. Empty if the page could not be read."""
    product = read_product(html, asin, source)
    return with_versions(html, product) if product.title else []


def _pairs(area: Node) -> Iterator[tuple[str, str]]:
    """Name and value from the rows of a table, or from a list with the names in bold."""
    for node in area.walk():
        cells: list[Node] = []
        if node.tag == "tr":
            cells = [n for n in node.walk() if n.tag in ("th", "td")]
        elif node.tag == "li":
            bold = node.find(lambda n: n.tag == "span" and n.has_class("a-text-bold"))
            if bold is not None and bold.parent is not None:
                cells = [n for n in bold.parent.children if isinstance(n, Node)]
        if len(cells) == 2:
            name, value = (squeeze(_INVISIBLE.sub("", c.text())) for c in cells)
            name = name.rstrip(": ")
            if name and value and len(name) < 60:
                yield name, value[:300]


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
    capabilities = frozenset({CAP_IDENTIFIER, CAP_KEYWORD, CAP_PRODUCT})
    identifier_batch_size = 1
    #: One call more than there are tabs waits in line, so there is no gap.
    concurrency = browser.LANES[AMAZON] + 1

    def __init__(
        self, config: AppConfig, pages: Browser | None = None, base: str = "https://www.amazon.de"
    ) -> None:
        self._pages = pages or browser.acquire(config)
        self._base = base
        self._requests = 0

    async def _search(self, query: str, *, for_code: bool = False) -> list[Candidate]:
        self._requests += 1
        url = f"{self._base}/s?{urlencode({'k': query})}"
        page = await self._pages.load(AMAZON, url, _READY)
        return read_results(page.html, self.name, for_code=for_code)

    async def by_identifiers(self, codes: Sequence[str]) -> list[Candidate]:
        """Products Amazon returns for a code. The code is not confirmed by the product itself."""
        found: list[Candidate] = []
        for code in codes:
            results = await self._search(code.lstrip("0").zfill(12), for_code=True)
            if len(results) <= MAX_PER_CODE:
                found += [replace(c, gtins=(code,)) for c in results]
        return found

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]:
        query = squeeze(query)[:MAX_QUERY]
        return (await self._search(query))[: max(0, limit)] if query else []

    async def by_product(self, asin: str) -> list[Candidate]:
        """The product as its own page describes it, and its other sizes, colours and packs."""
        self._requests += 1
        page = await self._pages.load(AMAZON, f"{self._base}/dp/{asin}", PRODUCT_READY)
        # Amazon answers with another version if this one is no longer sold.
        shown = asin_from_url(page.url) or asin
        return read_product_page(page.html, shown, PAGE_SOURCE)

    async def by_image(self, image_url: str) -> list[Candidate]:
        raise NotImplementedError("Amazon search takes no pictures")

    def usage(self) -> Usage:
        return Usage(self.name, requests=self._requests)

    def policy(self) -> DataPolicy:
        return DataPolicy()

    async def aclose(self) -> None:
        await browser.release(self._pages)
