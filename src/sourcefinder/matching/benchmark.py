"""Measures how many automatic matches are right on real stores. A person has to check a random sample.

    python -m sourcefinder.matching.benchmark sample --out sample.csv --count 300
    (open sample.csv, compare each pair of pages, write y or n into the first column)
    python -m sourcefinder.matching.benchmark report sample.csv
    python -m sourcefinder.matching.benchmark replay sample.csv

``replay`` decides the checked pairs again with the current code and settings. Use it after changing a rule or
a threshold. docs/matching.md describes the whole procedure.
"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import asyncio
import csv
import math
import random
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ..config import data_dir, load_config
from ..db import Store
from ..models import MatchJob, MatchStatus, ResultQuery, ResultRow, Verdict
from . import create_matcher

TARGET = 0.98
COLUMNS = [
    "correct",
    "ebay_title",
    "amazon_title",
    "confidence",
    "ebay_url",
    "amazon_url",
    "reasons",
    "status",
    "scan_id",
    "listing_id",
    "asin",
]
_YES, _NO = {"y", "yes", "j", "ja", "1", "true"}, {"n", "no", "nein", "0", "false"}


@dataclass(frozen=True)
class Checked:
    correct: bool
    confidence: float
    ebay_title: str
    amazon_title: str
    scan_id: int
    listing_id: str
    asin: str


def lower_bound(right: int, total: int, z: float = 1.645) -> float:
    """One-sided 95 % lower limit of the true share (Wilson score interval)."""
    if not total:
        return 0.0
    share, square = right / total, z * z
    centre = share + square / (2 * total)
    spread = z * math.sqrt(share * (1 - share) / total + square / (4 * total * total))
    return max(0.0, (centre - spread) / (1 + square / total))


def draw_sample(
    store: Store, status: MatchStatus, count: int, seed: int, scans: Sequence[int] | None = None
) -> list[ResultRow]:
    """Random results with a proposed product. Demo scans are left out: they are synthetic."""
    query = ResultQuery(scan_ids=tuple(scans) if scans else None)
    picked: list[ResultRow] = []
    seen, offset, rng = 0, 0, random.Random(seed)
    while rows := store.results(query, offset, 2000):
        offset += len(rows)
        for row in rows:
            if row.status is not status or not row.asin:
                continue
            seen += 1  # reservoir sampling keeps memory small for any store size
            if len(picked) < count:
                picked.append(row)
            elif (slot := rng.randrange(seen)) < count:
                picked[slot] = row
    rng.shuffle(picked)
    return picked


def write_sample(store: Store, rows: Sequence[ResultRow], path: Path) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file, delimiter=";")
        writer.writerow(COLUMNS)
        for row in rows:
            item = store.detail(row.scan_id, row.listing_id)
            reasons = (
                [e for e in item.result.evidence if e.verdict is not Verdict.NEUTRAL]
                if item
                else []
            )
            writer.writerow(
                [
                    "",
                    _plain(row.ebay_title),
                    _plain(row.amazon_title or ""),
                    f"{row.confidence:.1f}",
                    row.ebay_url,
                    row.amazon_url,
                    _plain("; ".join(f"{e.name}: {e.detail}" for e in reasons)),
                    row.status.value,
                    row.scan_id,
                    row.listing_id,
                    row.asin,
                ]
            )


def _plain(text: str) -> str:
    """Titles come from strangers: keep a spreadsheet from running them as a formula."""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def read_checked(path: Path) -> tuple[list[Checked], int]:
    """The answered rows, and how many are still unanswered."""
    checked, open_rows = [], 0
    with path.open(encoding="utf-8-sig", newline="") as file:
        header = file.readline()
        file.seek(0)
        for number, row in enumerate(
            csv.DictReader(file, delimiter=";" if header.count(";") else ","), start=2
        ):
            answer = (row.get("correct") or "").strip().lower()
            if not answer:
                open_rows += 1
                continue
            if answer not in _YES | _NO:
                raise ValueError(
                    f"Line {number}: write y or n into the column 'correct', not {answer!r}"
                )
            checked.append(
                Checked(
                    answer in _YES,
                    float(row["confidence"].replace(",", ".")),
                    row["ebay_title"],
                    row["amazon_title"],
                    int(row["scan_id"]),
                    row["listing_id"],
                    row["asin"],
                )
            )
    return checked, open_rows


def report(checked: Sequence[Checked], open_rows: int = 0) -> str:
    if not checked:
        return "No row has been checked yet."
    right = sum(c.correct for c in checked)
    limit = lower_bound(right, len(checked))
    lines = [
        f"Checked: {len(checked)}, right: {right}, wrong: {len(checked) - right}, precision {right / len(checked):.1%}"
    ]
    lines.append(f"With 95 % confidence the true precision is at least {limit:.1%}")
    if open_rows:
        lines.append(
            f"{open_rows} rows are unchecked. Skipping hard cases makes the result look better than it is."
        )
    lines.append(
        f"Target of more than {TARGET:.0%}: "
        + ("shown by this sample" if limit > TARGET else "NOT shown by this sample")
    )
    for low, high in ((90, 95), (95, 99), (99, 100.1)):
        part = [c.correct for c in checked if low <= c.confidence < high]
        if part:
            lines.append(
                f"  confidence {low} to {min(high, 100):.0f}: {sum(part)} of {len(part)} right"
            )
    lines += [
        f"  WRONG {c.asin} ({c.confidence:.0f}): {c.ebay_title} <> {c.amazon_title}"
        for c in checked
        if not c.correct
    ]
    return "\n".join(lines)


async def replay(store: Store, checked: Sequence[Checked]) -> str:
    """Decide the checked pairs again, each with all candidates that the scan stored."""
    matcher = create_matcher(load_config())
    kept = lost = prevented = still_wrong = missing = 0
    try:
        for c in checked:
            item = store.detail(c.scan_id, c.listing_id)
            if item is None or item.result.candidate is None:
                missing += 1
                continue
            candidates = (item.result.candidate, *item.result.alternatives)
            prepared = await matcher.prepare(item.listing, candidates)
            result = (
                await asyncio.to_thread(
                    matcher.match_batch, [MatchJob(item.listing, candidates, prepared)]
                )
            )[0]
            exact = (
                result.status is MatchStatus.EXACT
                and result.candidate is not None
                and result.candidate.asin == c.asin
            )
            kept += c.correct and exact
            lost += c.correct and not exact
            still_wrong += not c.correct and exact
            prevented += not c.correct and not exact
    finally:
        matcher.close()
        await matcher.aclose()
    text = f"Right matches: {kept} still automatic, {lost} no longer. Wrong matches: {still_wrong} still automatic, {prevented} prevented."
    return text + (f" {missing} rows are not in the database any more." if missing else "")


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="benchmark", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--db", type=Path, default=None, help="database file (default: the app's own)"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("sample", help="draw random matches to check by hand")
    sample.add_argument("--out", type=Path, required=True)
    sample.add_argument("--count", type=int, default=300)
    sample.add_argument("--status", choices=["exact", "review"], default="exact")
    sample.add_argument(
        "--scan", type=int, action="append", help="only this scan (can be repeated)"
    )
    sample.add_argument("--seed", type=int, default=1)
    for name, text in (
        ("report", "compute precision from a checked sample"),
        ("replay", "decide a checked sample again"),
    ):
        commands.add_parser(name, help=text).add_argument("file", type=Path)
    args = parser.parse_args(arguments)

    if args.command == "report":
        try:
            print(report(*read_checked(args.file)))
        except (OSError, ValueError, KeyError) as error:
            print(f"Cannot read the sample: {error}", file=sys.stderr)
            return 1
        return 0
    path = args.db or data_dir() / "sourcefinder.db"
    if not path.is_file():
        print(f"There is no database at {path}. Scan a store first.", file=sys.stderr)
        return 1
    store = Store(path)
    try:
        if args.command == "replay":
            print(asyncio.run(replay(store, read_checked(args.file)[0])))
            return 0
        if args.out.exists():
            print(
                f"{args.out} exists already and may hold your answers. Choose another name.",
                file=sys.stderr,
            )
            return 1
        rows = draw_sample(store, MatchStatus(args.status), args.count, args.seed, args.scan)
        write_sample(store, rows, args.out)
        print(
            f"{len(rows)} rows written to {args.out}. Write y or n into the first column of every row."
        )
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
