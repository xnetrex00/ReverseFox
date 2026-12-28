"""The log as one file, to find out why a scan was slow or stopped."""

from __future__ import annotations

import csv
import io
import json
import platform
import sqlite3
import zipfile
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import closing
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .config import AppConfig, data_dir, default_csv_folder
from .db.store import Look

DATABASE = "sourcefinder.db"
#: The newest scans are described, and the reasons of this many of their results.
_SCANS, _RESULTS = 20, 5000
#: So many of the newest results are listed. A line takes about 150 bytes in the file.
_PRODUCTS = 50_000


def save_log(config: AppConfig, folder: Path | None = None) -> Path:
    """Write the log files and a summary to one zip file. Returns its path.

    The summary counts results. ``products.csv`` lists them, because only the titles and pictures
    show why a match was missed or wrong. Of the websites the file holds only the pages with which
    they kept the app out: nothing else shows the reason.
    """
    folder = folder or default_csv_folder()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"SourceFinder log {datetime.now():%Y-%m-%d %H-%M-%S}.zip"
    data = data_dir()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("summary.txt", "\n".join(_summary(config, data / DATABASE)) + "\n")
        with (
            archive.open("products.csv", "w") as raw,
            io.TextIOWrapper(raw, "utf-8-sig", newline="") as text,
        ):
            csv.writer(text).writerows(_products(data / DATABASE))
        logs = data / "logs"
        files = [*sorted(logs.glob("sourcefinder.log*")), *sorted(logs.glob("page-*.html"))]
        for file in [*files, data / "pace.json"]:
            if file.is_file():
                archive.writestr(file.name, file.read_bytes())
    return path


def _summary(config: AppConfig, database: Path) -> Iterator[str]:
    yield f"SourceFinder {__version__}, {platform.platform()}, {datetime.now():%Y-%m-%d %H:%M}"
    settings = asdict(config)
    del settings["queue"]["folder"]  # it may contain the user's name
    yield f"Settings: {json.dumps(settings)}"
    if not database.is_file():
        yield "No scans yet"
        return
    try:
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=10)) as db:
            yield from _scans(db)
    except sqlite3.Error as exc:
        yield f"The database could not be read: {exc}"


_COLUMNS = (
    *("scan", "ebay_item", "ebay_title", "ebay_picture", "page_read", "status", "confidence"),
    *("searched", "decision", "asin", "amazon_title", "amazon_picture", "reasons", "others"),
)


def _products(database: Path) -> Iterator[Sequence[object]]:
    """The results of the newest scans, one line each."""
    yield _COLUMNS
    if not database.is_file():
        return
    try:
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=10)) as db:
            for scan, item, payload, status, confidence, searched, decision, result in db.execute(
                "SELECT m.scan_id, m.listing_id, l.payload, m.status, m.confidence, m.searched,"
                " m.decision, m.result FROM matches m JOIN listings l ON l.id = m.listing_row"
                " WHERE m.scan_id IN (SELECT id FROM scans WHERE demo = 0)"
                " ORDER BY m.id DESC LIMIT ?",
                (_PRODUCTS,),
            ):
                try:
                    listing, found = json.loads(payload), json.loads(result)
                    best = found["candidate"] or {}
                    yield (
                        *(
                            scan,
                            item,
                            listing["title"],
                            _first(listing),
                            bool(listing.get("enriched")),
                        ),
                        *(status, round(confidence, 1), searched, decision),
                        *(best.get("asin", ""), best.get("title", ""), _first(best)),
                        " | ".join(f"{n} {v}: {d}" for n, _score, v, d in found["evidence"]),
                        " | ".join(f"{c['asin']} {c['title']}" for c in found["alternatives"][:3]),
                    )
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    except sqlite3.Error as exc:
        yield (f"The database could not be read: {exc}",)


def _first(product: dict[str, Any]) -> str:
    return next(iter(product.get("image_urls") or ()), "")


def _scans(db: sqlite3.Connection) -> Iterator[str]:
    scans = db.execute(
        "SELECT id, mode, state, issue, demo, created_at, updated_at FROM scans"
        " ORDER BY id DESC LIMIT ?",
        (_SCANS,),
    ).fetchall()
    for scan_id, mode, state, issue, demo, created, updated in scans:
        found = db.execute("SELECT COUNT(*) FROM listings WHERE scan_id = ?", (scan_id,))
        yield (
            f"\nScan {scan_id}: {mode}{', demo' if demo else ''}, {state} ({issue}), "
            f"{_time(created)} to {_time(updated)}, {found.fetchone()[0]} products"
        )
        for status, decision, searched, count in db.execute(
            "SELECT status, decision, searched, COUNT(*) FROM matches WHERE scan_id = ?"
            " GROUP BY status, decision, searched",
            (scan_id,),
        ):
            looks = Look(searched & ~1)
            names = " and ".join(str(look.name).lower() for look in looks)
            state = ", put back" if not searched else f", waits for {names}" if looks else ""
            yield f"  {status}, decision {decision}{state}: {count}"
        for provider, requests in db.execute(
            "SELECT provider, SUM(requests) FROM provider_usage WHERE scan_id = ?"
            " GROUP BY provider",
            (scan_id,),
        ):
            yield f"  requests to {provider}: {requests}"
        yield from _reasons(db, scan_id)


def _reasons(db: sqlite3.Connection, scan_id: int) -> Iterator[str]:
    """What spoke for and against the results that nobody has settled, counted."""
    counts: Counter[tuple[str, str, str]] = Counter()
    for status, result in db.execute(
        "SELECT status, result FROM matches WHERE scan_id = ? AND status IN ('review', 'not_found')"
        " AND decision = 'none' ORDER BY id DESC LIMIT ?",
        (scan_id, _RESULTS),
    ):
        try:
            for name, _score, verdict, _detail in json.loads(result)["evidence"]:
                counts[status, name, verdict] += 1
        except (ValueError, KeyError, TypeError):
            continue
    for (status, name, verdict), count in counts.most_common(30):
        yield f"  {status}: {name} {verdict} {count} times"


def _time(stamp: float) -> str:
    return f"{datetime.fromtimestamp(stamp):%Y-%m-%d %H:%M}"
