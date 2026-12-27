"""Three sizes of one sandal, from the search to the link, with the real matcher and database."""

from __future__ import annotations

import time
from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np

from sourcefinder.config import AppConfig, MatchingConfig
from sourcefinder.db import Store
from sourcefinder.engine import Components, Controller
from sourcefinder.interfaces import CAP_KEYWORD, CAP_PRODUCT
from sourcefinder.matching import ProductMatcher
from sourcefinder.models import (
    VERSIONS,
    Candidate,
    DataPolicy,
    Listing,
    MatchStatus,
    Partition,
    PartitionStatus,
    ResultQuery,
    Usage,
)

TITLE = "Riemchensandale Sommer Damen flach"
PHOTO = "https://m.media-amazon.com/images/I/71main.jpg"
SIZES = ("38", "39", "40")


class Shop:
    name, concurrency, enrich_batch_size = "shop", 1, 1
    opened = 0

    async def resolve_seller(self, text: str) -> str:
        return text

    async def discover(self, seller: str, resume: Sequence[Partition] = ()):  # type: ignore[no-untyped-def]
        listings = [
            Listing(size, seller, f"{TITLE} Beige Gr. {size}", image_urls=(f"ebay-{size}",))
            for size in SIZES
        ]
        yield listings, Partition("all", PartitionStatus.COMPLETE, 3, 3)

    async def enrich(self, listings: Sequence[Listing]) -> list[Listing]:
        self.opened += 1
        return list(listings)

    def usage(self) -> Usage:
        return Usage(self.name)

    def policy(self) -> DataPolicy:
        return DataPolicy()

    async def aclose(self) -> None: ...


class Amazon(Shop):
    """Its search shows only size 38."""

    name, identifier_batch_size = "amazon_search", 1
    capabilities = frozenset({CAP_KEYWORD, CAP_PRODUCT})

    def __init__(self) -> None:
        self.pages: list[str] = []

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]:
        self.pages.append(query)
        return [Candidate("B000000038", f"{TITLE}, Beige, 38 EU", (PHOTO,), source=self.name)]

    async def by_product(self, asin: str) -> list[Candidate]:
        self.pages.append(asin)
        return [
            Candidate(
                f"B0000000{size}",
                f"{TITLE}, Beige, Größe {size}",
                (PHOTO,),
                attributes={"Größe": size, VERSIONS: "Größe"},
                size=size,
                source="amazon_page",
            )
            for size in SIZES
        ]


class Photo:
    async def fetch(self, url: str) -> bytes | None:
        rng = np.random.default_rng(1)
        blocks = rng.integers(0, 255, (12, 12, 3), dtype=np.uint8)
        picture = cv2.resize(blocks, (500, 500), interpolation=cv2.INTER_CUBIC)
        return cv2.imencode(".jpg", picture)[1].tobytes()

    async def aclose(self) -> None: ...


def test_every_size_gets_its_own_link(tmp_path: Path) -> None:
    shop, amazon = Shop(), Amazon()
    matcher = ProductMatcher(MatchingConfig(), Photo(), embedder=lambda: None)
    store = Store(tmp_path / "sf.db")
    controller = Controller(
        store,
        AppConfig(),
        Components(
            lambda *_: shop,  # type: ignore[arg-type]
            lambda *_: [amazon],  # type: ignore[list-item]
            lambda *_: matcher,
            lambda _: [],
        ),
    )
    try:
        (scan_id,) = controller.start(["shop"])
        for _ in range(600):
            if not controller.scans()[0].progress.state.is_active:
                break
            time.sleep(0.05)
        rows = controller.results(ResultQuery((scan_id,)), 0, 10)
    finally:
        controller.shutdown()
        store.close()
    assert {(r.listing_id, r.asin, r.status) for r in rows} == {
        (size, f"B0000000{size}", MatchStatus.EXACT) for size in SIZES
    }
    assert amazon.pages.count("B000000038") == 1  # one product page serves all sizes
    assert shop.opened == 0
