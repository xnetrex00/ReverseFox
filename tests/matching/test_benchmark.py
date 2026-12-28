import csv

import pytest

from sourcefinder.db import Store
from sourcefinder.db.store import FinishedListing
from sourcefinder.matching import benchmark
from sourcefinder.matching.benchmark import Checked, lower_bound, report
from sourcefinder.models import (
    Candidate,
    Listing,
    MatchResult,
    MatchStatus,
    Partition,
    PartitionStatus,
    Source,
)


@pytest.mark.parametrize(
    ("right", "total", "limit"),
    [(100, 100, 0.974), (150, 150, 0.982), (300, 300, 0.991), (297, 300, 0.975), (0, 0, 0)],
)
def test_lower_bound(right, total, limit):
    assert lower_bound(right, total) == pytest.approx(limit, abs=0.001)


def checked(right, wrong):
    row = ("Titel", "Title", 1, "1", "B000000001")
    return [Checked(True, 97, *row)] * right + [Checked(False, 91, *row)] * wrong


def test_target_is_only_claimed_with_enough_evidence():
    assert "NOT shown" in report(checked(50, 0))
    assert "NOT shown" in report(checked(290, 10))
    assert "NOT shown" not in report(checked(300, 0))
    assert "WRONG B000000001" in report(checked(290, 10))


def fill_database(path, source):
    """Twenty stored listings with an exact match each."""
    store = Store(path)
    scan = store.create_scan(source, "shop", "shop")
    listings = [
        Listing(listing_id=str(i), seller="shop", title=f"=Sony WH-10{i}XM4 Kopfhörer schwarz")
        for i in range(10, 30)
    ]
    store.save_page(scan, listings, Partition("all", PartitionStatus.COMPLETE))
    finished = []
    for pending in store.pending(scan, 0, 100):
        found = Candidate(
            asin=f"B0000000{pending.listing.listing_id}", title=pending.listing.title[1:]
        )
        result = MatchResult(pending.listing.listing_id, MatchStatus.EXACT, 97.0, found)
        finished.append(
            FinishedListing(pending.row, pending.listing.listing_id, pending.fingerprint, result)
        )
    store.save_results(scan, finished, "1")
    store.close()


def test_sample_report_and_replay(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path))
    fill_database(tmp_path / "sourcefinder.db", Source.EBAY)
    out = tmp_path / "sample.csv"
    assert benchmark.main(["sample", "--out", str(out), "--count", "10"]) == 0
    with out.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.reader(file, delimiter=";"))
    assert rows[0] == benchmark.COLUMNS and len(rows) == 11
    assert all(row[1].startswith("'=") for row in rows[1:])  # no formula from a stranger's title
    for number, row in enumerate(rows[1:]):
        row[0] = "y" if number else "n"
    with out.open("w", encoding="utf-8-sig", newline="") as file:
        csv.writer(file, delimiter=";").writerows(rows)

    assert benchmark.main(["sample", "--out", str(out)]) == 1  # answers are not overwritten
    assert benchmark.main(["report", str(out)]) == 0
    assert "Checked: 10, right: 9, wrong: 1" in capsys.readouterr().out
    assert benchmark.main(["replay", str(out)]) == 0
    assert (
        "Right matches: 9 still automatic, 0 no longer. Wrong matches: 1 still"
        in capsys.readouterr().out
    )


def test_demo_scans_are_left_out(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path))
    fill_database(tmp_path / "sourcefinder.db", Source.DEMO)
    assert benchmark.main(["sample", "--out", str(tmp_path / "s.csv")]) == 0
    assert "0 rows" in capsys.readouterr().out


def test_unclear_answer_is_named(tmp_path, capsys):
    file = tmp_path / "s.csv"
    file.write_text("correct;confidence\nmaybe;95\n", "utf-8")
    assert benchmark.main(["report", str(file)]) == 1
    assert "Line 2" in capsys.readouterr().err


def test_missing_database(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path))
    assert benchmark.main(["sample", "--out", str(tmp_path / "s.csv")]) == 1
    assert "Scan a store first" in capsys.readouterr().err
