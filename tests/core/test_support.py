"""The log file that a user can send when something went wrong."""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from fakes import FakeAmazon, FakeMatcher, FakeStore, Rig, asin, make_listing

from sourcefinder.config import AppConfig
from sourcefinder.db import Store
from sourcefinder.models import MatchJob, MatchResult, MatchStatus
from sourcefinder.support import DATABASE, save_log


class Unsure(FakeMatcher):
    """Certain about even numbers only."""

    def match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
        return [self._judge(job) for job in jobs]

    def _judge(self, job: MatchJob) -> MatchResult:
        item = job.listing.listing_id
        if not job.candidates:
            return MatchResult(item, MatchStatus.NOT_FOUND)
        status = MatchStatus.REVIEW if int(item.split("-")[1]) % 2 else MatchStatus.EXACT
        return MatchResult(item, status, 70.0, job.candidates[0])


def test_every_result_is_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    listings = [
        replace(make_listing(n, image_urls=(f"https://i/{n}",)), title=f'Größe; "{n}", Product {n}')
        for n in range(6)
    ]
    rig = Rig(
        Store(tmp_path / "data" / DATABASE), FakeStore(listings), FakeAmazon(known=4), Unsure()
    )
    try:
        rig.scan()
        rig.controller.reject("id-1", asin(1))
        path = save_log(AppConfig(), tmp_path)
    finally:
        rig.controller.shutdown()
    with zipfile.ZipFile(path) as archive:
        text = archive.read("products.csv").decode("utf-8-sig")
        summary = archive.read("summary.txt").decode()
    rows = {r["ebay_item"]: r for r in csv.DictReader(io.StringIO(text))}
    assert len(rows) == 6
    assert rows["id-0"]["ebay_title"] == 'Größe; "0", Product 0'
    assert rows["id-0"]["ebay_picture"] == "https://i/0"
    assert (rows["id-0"]["status"], rows["id-0"]["asin"]) == ("exact", asin(0))
    assert (rows["id-1"]["status"], rows["id-1"]["decision"]) == ("review", "rejected")
    assert rows["id-5"]["status"] == "not_found"
    assert "exact, decision none: 2" in summary


def test_without_a_scan_there_is_still_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path / "data"))
    with zipfile.ZipFile(save_log(AppConfig(), tmp_path)) as archive:
        assert archive.read("products.csv").decode("utf-8-sig").startswith("scan,ebay_item,")
