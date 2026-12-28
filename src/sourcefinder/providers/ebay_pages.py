"""Reads eBay.de shop pages and product pages.

eBay changes its page layout often, so the shop page reader does not depend on one set of
class names. It looks for links to ``/itm/<number>`` and takes the largest element around such
a link that mentions no other item as that item's card.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from ..models import VERSIONS, Listing
from .html import Document, Node, linked_objects, parse
from .text import parse_count, parse_price, squeeze

MAX_IMAGES = 12

_ITEM = re.compile(r"/itm/(?:[^/?#]*/)?(\d{9,14})(?=[/?#]|$)")
#: Lists and page areas. A card is always inside one of these.
_CONTAINERS = frozenset("root html body main section ul ol table tbody".split())
#: Areas with items that are not part of the shop's own list.
_FOREIGN = re.compile(r"carousel|merch|recently|recommend|similar-items", re.IGNORECASE)
#: From here on eBay shows results that only partly fit the search.
_LOOSE_RESULTS = "REWRITE_START"
_IMAGE = re.compile(r"https?://[a-z0-9.]*ebayimg\.com/[^\s\"',]+", re.IGNORECASE)
_IMAGE_SIZE = re.compile(r"/s-l\d+\.(\w+)$")
_TITLE_NOISE = re.compile(
    r"^(?:neues angebot|new listing)\b[\s:]*"
    r"|\s*(?:wird in (?:einem )?neue[mn] fenster(?: oder tab)? geöffnet"
    r"|opens in a new window(?: or tab)?)\s*$",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(r"shop on ebay", re.IGNORECASE)
_BIDS = re.compile(r"\b\d+\s+(?:gebote?|bids?)\b", re.IGNORECASE)
_BUY_NOW = re.compile(r"sofort-?kaufen|buy it now", re.IGNORECASE)
#: A price range means that the listing has several versions.
_PRICE_RANGE = re.compile(
    r"(?:EUR\s*[\d.,]+|[\d.,]+\s*(?:€|EUR))\s*(?:bis|to)\s*(?:EUR\s*)?\d", re.IGNORECASE
)
_TOTAL = re.compile(r"(\d[\d.,]*)\+?\s*(?:ergebnisse?|artikel|results?|items?)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ShopPage:
    listings: list[Listing]
    #: Number of items the shop has for this search, if the page says.
    total: int | None
    #: True or False if the page has a "next" button, otherwise None.
    has_next: bool | None
    #: Name of the seller that the links on the page point to.
    seller: str | None


# ------------------------------------------------------------------------------ shop pages


def read_shop_page(html: str, seller: str = "") -> ShopPage:
    document = parse(html)
    root = document.root
    links = _item_links(root)
    found_seller = _seller(root)
    listings: dict[str, Listing] = {}
    seen: set[int] = set()
    items = _items_per_node(links)
    for item, link in links:
        if item in listings:
            continue
        card = _card(link, items)
        if id(card) in seen:
            continue
        seen.add(id(card))
        listing = _listing(item, card, seller or found_seller or "")
        if listing:
            listings[item] = listing
    return ShopPage(list(listings.values()), _total(root), _has_next(root), found_seller)


def _item_links(root: Node) -> list[tuple[str, Node]]:
    """Links to the shop's own items in page order."""
    # On search pages the results have an area of their own.
    area = root.find(lambda n: n.get("id") == "srp-river-results") or root
    links = []
    for node in area.walk():
        if _LOOSE_RESULTS in node.get("class"):
            break
        found = _ITEM.search(node.get("href")) if node.tag == "a" else None
        if found and not any(_FOREIGN.search(above.names) for above in node.ancestors()):
            links.append((found[1], node))
    return links


def _items_per_node(links: list[tuple[str, Node]]) -> dict[int, set[str]]:
    """Which items are linked from inside an element. Two are enough to know it is no card."""
    items: dict[int, set[str]] = {}
    for item, link in links:
        for node in link.ancestors():
            inside = items.setdefault(id(node), set())
            if len(inside) < 2:
                inside.add(item)
    return items


def _card(link: Node, items: dict[int, set[str]]) -> Node:
    card = link
    for node in link.ancestors():
        if node.tag in _CONTAINERS or len(items[id(node)]) > 1:
            break
        card = node
        if node.tag in ("li", "article"):
            break
    return card


def _listing(item: str, card: Node, seller: str) -> Listing | None:
    title = _title(card)
    if not title or _PLACEHOLDER.search(title):
        return None
    text = card.text()
    if _BIDS.search(text) and not _BUY_NOW.search(text):
        return None  # an auction
    image = next(_images(card), None)
    price, currency = _price(card)
    # The picture's link may leave the variation out.
    links = [n.get("href") for n in card.walk() if n.tag == "a"]
    variations = (parse_qs(urlsplit(url).query).get("var", [""])[0] for url in links)
    variation = next((v for v in variations if v.isdigit() and v != "0"), None)
    return Listing(
        listing_id=item,
        seller=seller,
        title=title,
        url=f"https://www.ebay.de/itm/{item}",
        image_urls=(image,) if image else (),
        variation_id=variation,
        price=price,
        currency=currency,
        attributes={VERSIONS: "ja"} if _PRICE_RANGE.search(text) else {},
    )


def _title(card: Node) -> str:
    titles = [n.text() for n in card.walk() if n.has_class("title")]
    links = [n.text() for n in card.walk() if n.tag == "a"]
    pictures = [squeeze(n.get("alt")) for n in card.walk() if n.tag == "img"]
    for options in (titles, links, pictures):
        best = max(map(_clean_title, options), key=len, default="")
        if len(best) >= 3:
            return best
    return ""


def _clean_title(text: str) -> str:
    previous = None
    while text != previous:
        previous, text = text, _TITLE_NOISE.sub("", text).strip()
    return text


def _images(area: Node) -> Iterator[str]:
    for node in area.walk():
        if node.tag in ("img", "source", "button"):
            for value in node.attrs.values():
                found = _IMAGE.search(value)
                if found:
                    yield _full_size(found[0])
                    break


def _full_size(url: str) -> str:
    """The same picture in the size that a picture search can work with."""
    url = url.replace("http://", "https://", 1).split("?")[0]
    return _IMAGE_SIZE.sub(r"/s-l1600.\1", url.replace("/thumbs/images/", "/images/"))


def _price(card: Node) -> tuple[float | None, str | None]:
    for node in card.walk():
        if node.has_class("price"):
            text = node.text()
            price = parse_price(text)
            if price is not None:
                return price, "EUR" if "EUR" in text.upper() or "€" in text else None
    return None, None


def _total(root: Node) -> int | None:
    for node in root.walk():
        names = node.names.lower()
        if "count" in names or "results" in names:
            text = node.text()
            found = _TOTAL.search(text) if len(text) < 200 else None
            if found:
                return parse_count(found[1])
    # What eBay shows below "no results" are other sellers' items.
    return 0 if root.find(lambda n: n.has_class("srp-save-null-search")) else None


def _has_next(root: Node) -> bool | None:
    button = root.find(lambda n: n.has_class("pagination__next"))
    if button is None:
        return None
    return button.tag == "a" and button.get("aria-disabled") != "true" and bool(button.get("href"))


def _seller(root: Node) -> str | None:
    """The seller that most links lead to. A shop's address name may differ from it."""
    names = Counter(
        name for n in root.walk() if n.tag == "a" and (name := seller_in_url(n.get("href")))
    )
    return names.most_common(1)[0][0] if names else None


def seller_in_url(url: str) -> str | None:
    if "_ssn=" in url:
        name = parse_qs(urlsplit(url).query).get("_ssn", [""])[0]
        if name:
            return name
    found = re.search(r"ebay\.de/usr/([^/?#]+)", url)
    return unquote(found[1]) if found else None


# --------------------------------------------------------------------------- product pages

_GTIN_NAMES = ("ean", "gtin", "upc", "isbn")
_FIELDS = {
    "brand": ("marke", "brand"),
    "mpn": ("herstellernummer", "mpn", "manufacturer part number"),
    "model": ("modell", "model", "modellnummer"),
    "color": ("farbe", "color", "colour"),
    "size": ("größe", "size"),
    "pack": (
        "anzahl der einheiten", "stückzahl", "anzahl in der packung", "packungsgröße",
        "number of items", "number in pack", "unit quantity",
    ),
}  # fmt: skip


@dataclass(slots=True)
class _Details:
    attributes: dict[str, str] = field(default_factory=dict)
    images: list[str] = field(default_factory=list)
    category: str | None = None


def read_item_page(html: str, listing: Listing) -> Listing:
    """Add what the product page says. Unchanged if the page shows no product."""
    document = parse(html)
    details = _details(document)
    product = next(linked_objects(document, "Product"), None)
    if not details.attributes and product is None:
        return listing
    by_name = {name.lower(): value for name, value in details.attributes.items()}

    def value(kind: str) -> str | None:
        return next((by_name[n] for n in _FIELDS[kind] if by_name.get(n)), None)

    gtins = [v for name, v in by_name.items() if name.split(" ")[0].strip(":") in _GTIN_NAMES]
    brand, mpn = value("brand"), value("mpn")
    if product:
        gtins += [str(v) for k, v in product.items() if k.startswith("gtin") and v]
        brand = brand or _name(product.get("brand"))
        mpn = mpn or _name(product.get("mpn"))
        pictures = product.get("image")
        for picture in pictures if isinstance(pictures, list) else [pictures]:
            if isinstance(picture, str) and _IMAGE.match(picture):
                details.images.insert(0, _full_size(picture))
    codes = [code for text in gtins for code in re.split(r"[,;/\s]+", text) if code.isdigit()]
    pack = re.search(r"\d+", value("pack") or "")
    return replace(
        listing,
        image_urls=tuple(dict.fromkeys([*listing.image_urls, *details.images]))[:MAX_IMAGES],
        gtins=tuple(dict.fromkeys(codes)),
        brand=brand,
        mpn=mpn,
        model=value("model"),
        attributes=details.attributes,
        color=value("color"),
        size=value("size"),
        quantity=int(pack[0]) or None if pack else None,
        category=details.category,
        enriched=True,
    )


def _name(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("name")
    return squeeze(value) or None if isinstance(value, str) else None


def _details(document: Document) -> _Details:
    root = document.root
    details = _Details()
    about = root.find(lambda n: "x-about-this-item" in f"{n.get('data-testid')} {n.names}")
    for name, value in _pairs(about or root):
        details.attributes.setdefault(name, value)
    choices = [
        name
        for node in root.walk()
        if "x-msku" in node.get("class") or "x-sku" in f"{node.get('data-testid')} {node.names}"
        if (name := squeeze(node.get("data-variation-name") or node.get("aria-label")))
    ]
    if choices or root.find(lambda n: "x-msku" in n.get("class")):
        # The page offers several versions and this listing does not say which one it is.
        details.attributes[VERSIONS] = ", ".join(dict.fromkeys(choices)) or "ja"
    gallery = root.find(lambda n: n.has_class("ux-image-carousel"))
    if gallery:
        details.images = list(dict.fromkeys(_images(gallery)))
    trail = next(linked_objects(document, "BreadcrumbList"), None)
    steps = trail.get("itemListElement") if trail else None
    if isinstance(steps, list) and steps and isinstance(steps[-1], dict):
        details.category = _name(steps[-1].get("name")) or _name(steps[-1].get("item"))
    return details


def _pairs(area: Node) -> Iterator[tuple[str, str]]:
    """Name and value of the attributes, in either of the two forms eBay has used."""
    for node in area.walk():
        name = value = None
        if node.has_class("ux-labels-values") and not node.has_class("ux-labels-values__"):
            name = node.find(lambda n: n.has_class("ux-labels-values__labels"))
            value = node.find(lambda n: n.has_class("ux-labels-values__values"))
        elif node.tag == "dt" and node.parent is not None:
            siblings = [c for c in node.parent.children if isinstance(c, Node)]
            after = siblings[siblings.index(node) + 1 :][:1]
            name, value = node, after[0] if after and after[0].tag == "dd" else None
        if name is not None and value is not None:
            label, text = name.text().rstrip(": "), value.text()
            if label and text and len(label) < 80:
                yield label, text[:500]
