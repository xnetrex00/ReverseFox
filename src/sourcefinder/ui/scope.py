"""Which scans the window covers: one store, the current batch or everything."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sourcefinder.models import ScanSummary
from sourcefinder.ui.text import scan_name


@dataclass(frozen=True)
class Scope:
    """Which scans the figures, the table and the export cover."""

    kind: str  # "scan", "batch" or "all"
    scan_ids: tuple[int, ...]
    title: str


def available_scopes(scans: Sequence[ScanSummary], batch: Sequence[int]) -> list[Scope]:
    by_id = {scan.scan_id: scan for scan in scans}
    current = tuple(scan_id for scan_id in batch if scan_id in by_id)
    result = []
    if len(current) > 1:
        result.append(Scope("batch", current, f"Current scan, {len(current)} stores"))
    names = [(scan_name(scan), scan.demo) for scan in scans]
    for scan in scans:
        title = scan_name(scan)
        if names.count((title, scan.demo)) > 1:
            title += f", {scan.created_at.astimezone():%d %b %H:%M}"
        result.append(Scope("scan", (scan.scan_id,), title))
    # A store that was scanned again counts once, with its latest scan.
    real = tuple(scan.scan_id for scan in scans if not scan.demo and not scan.outdated)
    if len(real) > 1:
        result.append(Scope("all", real, f"All stores, {len(real)}"))
    return result


def pick_scope(scopes: Sequence[Scope], wanted: tuple[str, tuple[int, ...]] | None) -> Scope | None:
    if wanted is not None:
        kind, ids = wanted
        for scope in scopes:
            if scope.kind == kind and (kind == "all" or scope.scan_ids == ids):
                return scope
    return scopes[0] if scopes else None
