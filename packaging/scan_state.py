"""What a database holds, as JSON for the checks: python scan_state.py DATABASE REPORT"""

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def main(database: Path, report: Path) -> None:
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=30)) as db:
        count = lambda query: db.execute(query).fetchone()[0]  # noqa: E731
        state = {
            "version": count("PRAGMA user_version"),
            "intact": count("PRAGMA quick_check") == "ok",
            "scans": count("SELECT COUNT(*) FROM scans"),
            "states": [row[0] for row in db.execute("SELECT state FROM scans ORDER BY id")],
            "listings": count("SELECT COUNT(*) FROM listings"),
            "results": count("SELECT COUNT(*) FROM matches"),
            "twice": count(
                "SELECT COUNT(*) FROM (SELECT 1 FROM matches GROUP BY scan_id, listing_id"
                " HAVING COUNT(*) > 1)"
            ),
            "links": [
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT link_asin FROM matches WHERE link_asin IS NOT NULL LIMIT 1000"
                )
            ],
        }
    report.write_text(json.dumps(state, indent=2), "utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
