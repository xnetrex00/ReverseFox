"""Amazon.de products in the results of Google's reverse image search (Google Lens).

The address of the eBay picture goes to Lens. The picture itself is not uploaded.

Where a result leads is not always written in its link: Google often puts an address of its own
there ("google.com/goto?url=...") that says nothing about the shop. The result still names the
shop, so those that name Amazon.de are opened in the browser, and the product page tells the
rest. If the page names Amazon.de products in the clear, nothing has to be opened.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from urllib.parse import urlencode, urljoin, urlsplit

from ..config import AppConfig
from ..interfaces import CAP_IMAGE, InvalidResponse
from ..models import Candidate, DataPolicy, Usage
from . import amazon, browser
from .browser import AMAZON, GOOGLE, Browser
from .html import Node, parse
from .manual import asin_from_link
from .text import squeeze

log = logging.getLogger(__name__)

MAX_RESULTS = 10
#: Every product page takes a turn on Amazon, so only the best results are opened.
MAX_OPENED = 2
#: Any result: then the search is done, whether or not Amazon is among the results.
_READY = "a[href*='/goto?url='], a[href^='http']:not([href*='google.'])"
_NOTHING = re.compile(
    r"keine (?:treffer|ergebnisse|übereinstimmung)|no (?:matches|results)|did not match any",
    re.IGNORECASE,
)
_GOOGLE = re.compile(r"(?:[\w-]+\.)*(?:google\.[a-z.]{2,6}|gstatic\.com|googleusercontent\.com)")
_SITE = re.compile(r"\s*[:|\-–]\s*Amazon\.de\b.*$|^\s*Amazon(?:\.de)?\s*[:|\-–]?\s+", re.IGNORECASE)
_PRICE = re.compile(r"\s*(?:\d[\d.,]*\s*€|€\s*\d[\d.,]*|EUR\s*\d[\d.,]*)\*?.*$")
#: How a result names the shop. "Halter für Amazon Echo" does not mean that Amazon sells it.
_SHOP = re.compile(r"\bamazon\.de\b|^amazon$", re.IGNORECASE)

#: In the page's scripts: the address of a result's page, followed by its title.
_TEXT = r'"((?:[^"\\]|\\.)*)"'
_IN_SCRIPT = re.compile(r'"(https?:(?:\\?/){2}(?:www\.)?amazon\.de(?:[^"\\]|\\.)*)"\s*,\s*' + _TEXT)
#: ... and in front of it the pictures: first the thumbnail, then the shop's own.
_SCRIPT_PICTURE = re.compile(r'\["(https:(?:[^"\\]|\\.)*)"\s*,\s*\d+\s*,\s*\d+\s*\]')
_PICTURES_BEFORE = 3000


@dataclass(slots=True)
class HiddenResult:
    """A result from Amazon.de whose link does not say which product it is."""

    link: str
    title: str = ""


@dataclass(slots=True)
class LensPage:
    products: list[Candidate] = field(default_factory=list)
    hidden: list[HiddenResult] = field(default_factory=list)
    #: Links to results of all shops.
    links: int = 0


def read_results(html: str, source: str) -> LensPage:
    page = LensPage()
    root = parse(html).root
    found: dict[str, Candidate] = {}
    wrapped: list[tuple[str, Node]] = []
    for link in root.walk():
        href = link.get("href") if link.tag == "a" else ""
        if asin := asin_from_link(href):
            page.links += 1
            picture = next(
                (n.get("src") for n in link.walk() if n.tag == "img" and _is_picture(n)), ""
            )
            _add(found, asin, _title(link), (picture,) if picture else (), source)
        elif _is_wrapped(href):
            page.links += 1
            wrapped.append((href, link))
        elif href.startswith("http") and not _GOOGLE.fullmatch(urlsplit(href).hostname or ""):
            page.links += 1
    for asin, title, pictures in _from_scripts(html):
        page.links += 1
        _add(found, asin, title, pictures, source)
    # Without a title nothing could be compared.
    page.products = [c for c in found.values() if c.title][:MAX_RESULTS]
    page.hidden = _hidden(wrapped)
    if not page.links and not _NOTHING.search(root.text()):
        raise InvalidResponse(
            "The page of Google Lens could not be read. Google may have changed its pages."
        )
    return page


def _add(
    found: dict[str, Candidate], asin: str, title: str, pictures: tuple[str, ...], source: str
) -> None:
    known = found.get(asin) or Candidate(asin=asin, source=source, by_picture=True)
    found[asin] = replace(
        known,
        title=max(known.title, title, key=len),
        image_urls=tuple(dict.fromkeys([*known.image_urls, *pictures])),
    )


def _is_wrapped(href: str) -> bool:
    try:
        parts = urlsplit(href)
        ours = not parts.netloc or bool(_GOOGLE.fullmatch(parts.hostname or ""))
    except ValueError:
        return False
    return ours and parts.path == "/goto" and "url=" in parts.query


def _hidden(wrapped: list[tuple[str, Node]]) -> list[HiddenResult]:
    """The results that name Amazon.de as their shop, in the order of the page."""
    inside: dict[int, set[str]] = {}
    for href, link in wrapped:
        for node in link.ancestors():
            inside.setdefault(id(node), set()).add(href)
    results: dict[str, HiddenResult] = {}
    for href, link in wrapped:
        # The name of the shop may stand next to the link: look at all that belongs to it alone.
        card = link
        for node in link.ancestors():
            if len(inside[id(node)]) > 1 or node.tag in ("body", "html", "root"):
                break
            card = node
        if any(_SHOP.search(text) for text in _texts(card)):
            result = results.setdefault(href, HiddenResult(href))
            result.title = max(result.title, _title(link), key=len)
    return list(results.values())


def _texts(area: Node) -> Iterator[str]:
    for node in area.walk():
        yield from (squeeze(c) for c in node.children if isinstance(c, str))
        yield from (squeeze(node.get(name)) for name in ("aria-label", "title", "alt"))


def _from_scripts(html: str) -> Iterator[tuple[str, str, tuple[str, ...]]]:
    for match in _IN_SCRIPT.finditer(html):
        asin, title = asin_from_link(_unescape(match[1])), squeeze(_unescape(match[2]))
        if asin is None or len(title) < 8 or title.startswith("http"):
            continue
        before = html[max(0, match.start() - _PICTURES_BEFORE) : match.start()]
        # What stands before the previous result belongs to that one.
        before = before[max((m.end() for m in _IN_SCRIPT.finditer(before)), default=0) :]
        pictures = [_unescape(p) for p in _SCRIPT_PICTURE.findall(before)[-2:]]
        yield asin, _clean(title), tuple(reversed(pictures))


def _unescape(text: str) -> str:
    try:
        return str(json.loads('"' + re.sub(r"\\x([0-9a-fA-F]{2})", r"\\u00\1", text) + '"'))
    except ValueError:
        return ""


def _is_picture(node: Node) -> bool:
    return node.get("src").startswith("https://") and "favicon" not in node.get("src")


def _clean(title: str) -> str:
    return _PRICE.sub("", _SITE.sub("", title)).strip()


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
    #: One call more than there are tabs waits in line, so there is no gap.
    concurrency = browser.LANES[GOOGLE] + 1

    def __init__(
        self, config: AppConfig, pages: Browser | None = None, base: str = "https://lens.google.com"
    ) -> None:
        self._pages = pages or browser.acquire(config)
        self._base = base
        self._requests = 0
        #: Results by picture address that name Amazon.de and have not been opened.
        self._unopened: dict[str, list[HiddenResult]] = {}

    async def by_image(self, image_url: str) -> list[Candidate]:
        """Products with a readable link. ``unopened`` tells whether Google hides more of them."""
        if not image_url.startswith("https://"):
            return []
        self._requests += 1
        query = urlencode({"url": image_url, "hl": "de"})
        page = await self._pages.load(
            GOOGLE, f"{self._base}/uploadbyurl?{query}", _READY, grows=True
        )
        results = read_results(page.html, self.name)
        log.info(
            "Lens: %d result links, %d Amazon.de products, %d more behind Google's links",
            results.links,
            len(results.products),
            len(results.hidden),
        )
        if not results.products and results.hidden:
            self._unopened[image_url] = [
                HiddenResult(urljoin(page.url, r.link), r.title)
                for r in results.hidden[:MAX_OPENED]
            ]
        return results.products

    def unopened(self, image_url: str) -> bool:
        """Whether ``more_by_image`` has something to open."""
        return bool(self._unopened.get(image_url))

    async def more_by_image(self, image_url: str) -> list[Candidate]:
        """The next product behind Google's links. Each one costs a page of Amazon, not of Google.

        So the second one is opened only if the first one did not settle the search. If Amazon
        does not answer, the link stays for a later try.
        """
        while results := self._unopened.get(image_url):
            result = results[0]
            versions = await self._open(result.link, result.title)
            results.pop(0)
            if versions:
                return versions
        self._unopened.pop(image_url, None)
        return []

    async def _open(self, link: str, title: str) -> list[Candidate]:
        """Follow the link as a click would. The product comes with its other sizes and colours."""
        page = await self._pages.load(AMAZON, link, amazon.PRODUCT_READY)
        asin = asin_from_link(page.url)
        if asin is None:
            log.info("Lens: a result for Amazon.de led to %s", urlsplit(page.url).hostname)
            return []
        product, *others = amazon.read_product_page(page.html, asin, self.name) or [
            Candidate(asin, title, source=self.name)
        ]
        same_look = product.image_urls
        others = [
            replace(c, by_picture=bool(same_look) and c.image_urls == same_look) for c in others
        ]
        return [replace(product, by_picture=True), *others] if product.title else []

    async def by_identifiers(self, codes: Sequence[str]) -> list[Candidate]:
        raise NotImplementedError("Google Lens takes only pictures")

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]:
        raise NotImplementedError("Google Lens takes only pictures")

    async def by_product(self, asin: str) -> list[Candidate]:
        raise NotImplementedError("Google Lens takes only pictures")

    def usage(self) -> Usage:
        return Usage(self.name, requests=self._requests)

    def policy(self) -> DataPolicy:
        return DataPolicy()

    async def aclose(self) -> None:
        await browser.release(self._pages)
