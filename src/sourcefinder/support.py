"""The log as one file, to find out why a scan was slow or stopped."""

from __future__ import annotations

import json
import platform
import sqlite3
import zipfile
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from . import __version__
from .config import AppConfig, data_dir, default_csv_folder

DATABASE = "sourcefinder.db"
#: The newest scans are described, and the reasons of this many of their results.
_SCANS, _RESULTS = 20, 5000


def save_log(config: AppConfig, folder: Path | None = None) -> Path:
    """Write the log files and a summary to one zip file. Returns its path.

    It holds no pages of the websites and no list of products.
    """
    folder = folder or default_csv_folder()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"SourceFinder log {datetime.now():%Y-%m-%d %H-%M-%S}.zip"
    data = data_dir()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("summary.txt", "\n".join(_summary(config, data / DATABASE)) + "\n")
        for file in [*sorted((data / "logs").glob("sourcefinder.log*")), data / "pace.json"]:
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
            yield f"  {status}, decision {decision}{'' if searched else ', put back'}: {count}"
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
