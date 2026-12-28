"""The listings of an eBay.de shop, read in the browser that the app controls."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from ..config import AppConfig
from ..interfaces import InvalidResponse, PageFailed, SellerNotFound
from ..models import DataPolicy, Listing, Partition, PartitionStatus, Usage
from . import browser
from .browser import EBAY, Browser
from .ebay_pages import ShopPage, read_item_page, read_shop_page

PAGE_SIZE = 240
#: eBay shows at most this many results for one search, whatever their real number.
RESULT_LIMIT = 10_000

_RESULTS_READY = "a[href*='/itm/'], .srp-save-null-search, .s-error"
_ITEM_READY = "h1, .error-header"
#: Empty pages in the middle of a list are loaded again this often before they count as its end.
_EMPTY_TRIES = 6
_SELLER_NAME = re.compile(r"[\w.\-*!$]{2,64}")
#: First cut of a large shop, in euros. Slices that are still too large are halved.
_PRICE_STEPS = (0.0, 5.0, 10.0, 15.0, 20.0, 30.0, 50.0, 80.0, 150.0, 400.0)


class EbayShopProvider:
    name = "ebay"
    enrich_batch_size = 1
    #: One call more than there are tabs waits in line, so there is no gap.
    concurrency = browser.LANES[EBAY] + 1

    def __init__(
        self, config: AppConfig, pages: Browser | None = None, base: str = "https://www.ebay.de"
    ) -> None:
        self._read_items = config.search.read_item_pages
        self._pages = pages or browser.acquire(config)
        self._base = base
        self._requests = 0
        #: How often a page of the list came without any product, by partition and page number.
        self._empty: Counter[tuple[str, int]] = Counter()

    async def _load(self, path: str, ready: str) -> tuple[int, str]:
        self._requests += 1
        page = await self._pages.load(EBAY, self._base + path, ready)
        return page.status, page.html

    # ------------------------------------------------------------------ seller

    async def resolve_seller(self, text: str) -> str:
        kind, name = parse_shop_input(text)
        if kind == "seller":
            return name
        # The name in a shop's address is not always the seller's name, but the page links it.
        path, ready = (
            (f"/itm/{name}", _ITEM_READY)
            if kind == "item"
            else (f"/str/{name}", "a[href*='/usr/']")
        )
        _, html = await self._load(path, ready)
        seller = read_shop_page(html).seller
        if not seller:
            raise SellerNotFound(
                "The seller's name is not on this page. Enter it directly: it is on the shop's "
                "About page."
            )
        return seller

    # ------------------------------------------------------------------ listings

    async def discover(
        self, seller: str, resume: Sequence[Partition] = ()
    ) -> AsyncIterator[tuple[list[Listing], Partition]]:
        stored = {p.key: p for p in resume} or {"all": Partition("all")}
        for part in resume:
            # The app may have closed between a split and its first slice.
            if part.status is PartitionStatus.SPLIT:
                stored = {c.key: c for c in _split(part)} | stored
        unfinished = (PartitionStatus.PENDING, PartitionStatus.FAILED)
        queue = [p for p in stored.values() if p.status in unfinished]
        while queue:
            part = queue.pop(0)
            async for listings, state in self._read_partition(seller, part):
                yield listings, state
                part = state
            if part.status is PartitionStatus.SPLIT:
                for child in _split(part):
                    if child.key not in stored:
                        stored[child.key] = child
                        queue.append(child)
                        yield [], child

    async def _read_partition(
        self, seller: str, part: Partition
    ) -> AsyncIterator[tuple[list[Listing], Partition]]:
        number = int(part.cursor or 1)
        seen: set[str] = set()
        while True:
            page = await self._shop_page(seller, part.key, number)
            total = page.total if page.total is not None else part.expected
            if not page.listings and (page.total is None or part.retrieved < page.total):
                self._empty[part.key, number] += 1
                if self._empty[part.key, number] <= _EMPTY_TRIES:
                    raise PageFailed(f"Page {number} of the shop's list came without products")
            if number == 1 and total is not None and total >= RESULT_LIMIT and _split(part):
                detail = f"eBay shows only {RESULT_LIMIT:,} results per search"
                yield [], replace(part, status=PartitionStatus.SPLIT, expected=total, detail=detail)
                return
            new = [item for item in page.listings if item.listing_id not in seen]
            seen.update(item.listing_id for item in new)
            retrieved = part.retrieved + len(new)
            # eBay repeats the last page when asked for one beyond it.
            finished = not new or page.has_next is False or number * PAGE_SIZE >= RESULT_LIMIT
            if page.has_next is None and total is not None and retrieved >= total:
                finished = True
            part = replace(part, expected=total, retrieved=retrieved, cursor=str(number + 1))
            if finished:
                complete = total is None or retrieved >= total
                part = replace(
                    part,
                    status=PartitionStatus.COMPLETE if complete else PartitionStatus.TRUNCATED,
                    detail="" if complete else f"eBay reports {total:,} items, {retrieved:,} found",
                )
            yield new, part
            if finished:
                return
            number += 1

    async def _shop_page(self, seller: str, key: str, number: int) -> ShopPage:
        query: dict[str, str | int] = {"_ssn": seller, "_ipg": PAGE_SIZE, "LH_BIN": 1}
        low, high = _prices(key)
        if low is not None:
            query["_udlo"] = f"{low:.2f}"
        if high is not None:
            query["_udhi"] = f"{high:.2f}"
        if number > 1:
            query["_pgn"] = number
        status, html = await self._load(f"/sch/i.html?{urlencode(query)}", _RESULTS_READY)
        page = read_shop_page(html, seller)
        if not page.listings and not page.total and number == 1 and key == "all":
            if status == 200 and page.total is None:
                raise InvalidResponse(
                    "The shop's product list could not be read. eBay may have changed its pages."
                )
            raise SellerNotFound(f"eBay shows no products for the seller {seller!r}")
        return page

    # ------------------------------------------------------------------ details

    async def enrich(self, listings: Sequence[Listing]) -> list[Listing]:
        if not self._read_items:
            return list(listings)
        result = []
        for listing in listings:
            path = f"/itm/{listing.listing_id}"
            if listing.variation_id:
                path += f"?var={listing.variation_id}"
            status, html = await self._load(path, _ITEM_READY)
            result.append(read_item_page(html, listing) if status == 200 else listing)
        return result

    def usage(self) -> Usage:
        return Usage(self.name, requests=self._requests)

    def policy(self) -> DataPolicy:
        return DataPolicy()

    async def aclose(self) -> None:
        await browser.release(self._pages)


def parse_shop_input(text: str) -> tuple[str, str]:
    """What the user entered: ("seller", name), ("shop", address name) or ("item", number)."""
    text = text.strip()
    if not re.search(r"[/:]", text):
        if not _SELLER_NAME.fullmatch(text) or text.lower().endswith("ebay.de"):
            raise SellerNotFound("Enter an eBay.de shop link or a seller name")
        return "seller", text
    try:
        parts = urlsplit(text if "://" in text else "https://" + text)
        host = (parts.hostname or "").lower()
    except ValueError:
        host = ""
    if host not in ("ebay.de", "www.ebay.de", "m.ebay.de"):
        raise SellerNotFound("Only links to eBay.de shops work")
    seller = parse_qs(parts.query).get("_ssn", [""])[0]
    if seller:
        return "seller", seller
    kind, _, rest = parts.path.strip("/").partition("/")
    names = [unquote(name) for name in rest.split("/") if name]
    if kind == "usr" and names:
        return "seller", names[0]
    if kind == "str" and names and _SELLER_NAME.fullmatch(names[0]):
        return "shop", names[0]
    if kind == "itm" and names and re.fullmatch(r"\d{9,14}", names[-1]):
        return "item", names[-1]
    raise SellerNotFound(
        "This is not a shop link. Open the shop on eBay.de and copy the address from there."
    )


# ----------------------------------------------------------------------------- price slices


def _prices(key: str) -> tuple[float | None, float | None]:
    """Bounds of a partition such as "price:5.00-9.99", "price:400.00-" or "all"."""
    if key == "all":
        return None, None
    low, _, high = key.removeprefix("price:").partition("-")
    return float(low), float(high) if high else None


def _split(part: Partition) -> list[Partition]:
    """Smaller slices that together cover ``part``. Empty if it cannot be cut any further."""
    low, high = _prices(part.key)
    if low is None:
        starts = list(_PRICE_STEPS)
    elif high is None:
        starts = [low, low * 2]
    else:
        middle = round((low + high) / 2, 2)
        if middle <= low:
            return []
        starts = [low, middle]
    ends = [round(start - 0.01, 2) for start in starts[1:]]
    keys = [f"price:{a:.2f}-{b:.2f}" for a, b in zip(starts, ends, strict=False)]
    keys.append(f"price:{starts[-1]:.2f}-" + (f"{high:.2f}" if high is not None else ""))
    return [Partition(key, parent=part.key) for key in keys]
