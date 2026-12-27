from datetime import datetime

import pytest

from sourcefinder.models import ExportFormat, ScanProgress, ScanState
from sourcefinder.ui import text
from sourcefinder.ui.link_finder import link_problem


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://www.ebay.de/str/technikdepot", ["https://www.ebay.de/str/technikdepot"]),
        ("  technik-depot  ", ["technik-depot"]),
        ("shop_a\nshop_b, shop_a", ["shop_a", "shop_b"]),
        ("ebay.de/usr/max", ["ebay.de/usr/max"]),
    ],
)
def test_accepts_stores(raw: str, expected: list[str]) -> None:
    assert text.parse_inputs(raw) == (expected, None)


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "https://www.amazon.de/dp/B000000000", "https://ebay.de.evil.example/str/x", "ä?ö"],
)
def test_refuses_other_input(raw: str) -> None:
    inputs, error = text.parse_inputs(raw)
    assert inputs == []
    assert error


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (5, "Under 1 min"),
        (240, "4 min"),
        (3600, "1 h"),
        (7800, "2 h 10 min"),
        (97200, "1 d 3 h"),
        (3595, "1 h"),
    ],
)
def test_duration(seconds: float, expected: str) -> None:
    assert text.duration(seconds) == expected


def test_no_time_is_invented() -> None:
    assert text.eta(ScanProgress(1, ScanState.RUNNING)) == "Calculating"
    assert text.eta(ScanProgress(1, ScanState.WAITING, eta_seconds=60)) == "–"
    assert text.eta(None) == "–"
    running = ScanProgress(1, ScanState.RUNNING, eta_seconds=240)
    assert text.eta(running) == "4 min"
    assert text.eta(running, more_queued=True) == "Over 4 min"


def test_export_names_are_safe_and_mark_demo_data() -> None:
    day = datetime(2026, 12, 27)
    csv, asin = ExportFormat.CSV, ExportFormat.ASIN
    assert text.export_name(["technik"], csv, demo=False, today=day) == (
        "amazon-links-technik-2026-12-27.csv"
    )
    assert (
        text.export_name(["a", "b"], asin, demo=False, today=day) == "asins-2-stores-2026-12-27.txt"
    )
    name = text.export_name(['../x:<y>"'], csv, demo=True, today=day)
    assert name.startswith("DEMO-")
    assert not set(name) & set('/\\:<>"|?*')


def test_link_problems_name_the_reason() -> None:
    assert "amazon.com" in link_problem("https://www.amazon.com/dp/B000000000")
    assert "Short links" in link_problem("https://amzn.eu/d/abc")
    assert "not a product page" in link_problem("https://www.amazon.de/s?k=lampe")
    assert "not an Amazon.de" in link_problem("hello")


def test_stamp_names_the_year_only_if_it_is_another_one() -> None:
    now = datetime(2027, 1, 2, 9, 0)
    assert text.stamp(datetime(2027, 1, 1, 8, 5), now) == "01 Jan, 08:05"
    assert text.stamp(datetime(2026, 12, 27, 12, 2), now) == "27 Dec 2026, 12:02"
