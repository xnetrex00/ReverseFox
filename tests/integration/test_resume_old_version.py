"""A scan that version 0.1.0 left unfinished goes on after an update.

``data/scan-0.1.0.sql`` was written by the released 0.1.0, whose process was killed in the middle
of the shop of ``large_shop``: 30 of 60 products found, 8 of them searched.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest
from large_shop import PRODUCTS, RANGES, LargeShop, create_controller
from test_browser_scan import asin, pytestmark, wait  # noqa: F401

from sourcefinder.engine import Controller
from sourcefinder.models import ScanState

DUMP = Path(__file__).with_name("data") / "scan-0.1.0.sql"


@pytest.fixture
def shop() -> Iterator[LargeShop]:
    shop = LargeShop()
    yield shop
    shop.server.shutdown()
    shop.server.server_close()


@pytest.fixture
def controller(tmp_path: Path, shop: LargeShop) -> Iterator[Controller]:
    database = tmp_path / "scan.db"
    with closing(sqlite3.connect(database)) as db:
        db.executescript(DUMP.read_text("utf-8"))
    controller = create_controller(database, shop)
    yield controller
    controller.shutdown()


def test_goes_on_where_it_stopped(controller: Controller, shop: LargeShop) -> None:
    (scan,) = controller.scans()
    before = scan.progress
    assert (before.state, before.discovered, before.scanned) == (ScanState.INTERRUPTED, 30, 8)
    assert scan.label == "nordwick_shop"
    assert scan.updated_at > scan.created_at + timedelta(seconds=1)  # its last result

    controller.resume([scan.scan_id])
    end = wait(controller, lambda p: p.state is ScanState.COMPLETED)
    assert (end.discovered, end.scanned) == (PRODUCTS, PRODUCTS)
    assert end.coverage_complete and not end.errors and not end.unsearched
    assert set(controller.links()) == {f"https://www.amazon.de/dp/{asin(n)}" for n in range(60)}
    # Only what was missing: the other half of the price ranges, and no product a second time.
    assert shop.pages == [(low, page) for low in RANGES[5:] for page in (1, 2)]
    assert len(shop.items) == len(set(shop.items)) and not set(shop.items) & set(range(8))
    assert len(controller.scans()) == 1
