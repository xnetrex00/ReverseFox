"""Formatting of everything the user reads, and parsing of what they paste. No Qt in here."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import PurePath
from urllib.parse import urlsplit

from sourcefinder.interfaces import SellerNotFound
from sourcefinder.models import (
    Decision,
    ExportFormat,
    Issue,
    MatchStatus,
    ResultRow,
    ScanProgress,
    ScanState,
    ScanSummary,
)
from sourcefinder.providers.ebay import parse_shop_input

STATE_LABELS = {
    ScanState.QUEUED: "Waiting to start",
    ScanState.RUNNING: "Scanning",
    ScanState.PAUSED: "Paused",
    ScanState.WAITING: "Waiting",
    ScanState.STOPPED: "Stopped",
    ScanState.INTERRUPTED: "Interrupted",
    ScanState.COMPLETED: "Scan complete",
    ScanState.FAILED: "Scan failed",
}

_SITES = ("eBay", "Amazon", "Google")
_SELLER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-*!$]{0,63}")
_EBAY_HOST = re.compile(r"(?:[a-z0-9-]+\.)*ebay\.(?:de|com|at|ch|co\.uk|fr|it|es|nl|be|pl|ie)")


def number(value: int) -> str:
    return f"{value:,}"


def plural(count: int, singular: str, many: str | None = None) -> str:
    return f"{number(count)} {singular if count == 1 else many or singular + 's'}"


def duration(seconds: float) -> str:
    if seconds < 60:
        return "Under 1 min"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} h" if hours else f"{days} d"


def stamp(when: datetime, now: datetime | None = None) -> str:
    """Day and time of the past. The year only if it is another one."""
    when = when.astimezone()
    this_year = when.year == (now or datetime.now()).astimezone().year
    return f"{when:%d %b, %H:%M}" if this_year else f"{when:%d %b %Y, %H:%M}"


def moment(when: datetime, now: datetime | None = None) -> str:
    """A point in time as the user would say it: "at 14:20", "tomorrow at 03:00"."""
    local, today = when.astimezone(), (now or datetime.now()).astimezone().date()
    days = (local.date() - today).days
    clock = f"at {local:%H:%M}"
    return clock if days <= 0 else f"tomorrow {clock}" if days == 1 else f"on {local:%d %b} {clock}"


def scan_name(scan: ScanSummary) -> str:
    """Seller name. Until the seller is known, the last part of the address that was entered."""
    if scan.demo:
        return "Demo store"
    name = scan.label or scan.input_text
    if "://" in name:
        return urlsplit(name).path.rstrip("/").split("/")[-1] or name
    return name


def store_key(text: str) -> tuple[str, str] | None:
    """The same for every way to write one address or name of a store. None if it is neither."""
    try:
        kind, name = parse_shop_input(text)
    except SellerNotFound:
        return None
    return kind, name.lower()


def site_away(progress: ScanProgress) -> str:
    """The website that asks a question or refuses access. Empty if none does."""
    if progress.issue not in (Issue.BLOCKED, Issue.RATE_LIMITED):
        return ""
    return next((site for site in _SITES if progress.message.startswith(site)), "")


def trouble(progress: ScanProgress) -> str:
    """The same in a few words, for a line that has to be understood at a glance."""
    site = site_away(progress)
    if not site:
        return ""
    return (
        f"{site} asks a question" if progress.issue is Issue.BLOCKED else f"{site} refuses access"
    )


def in_second_look(p: ScanProgress) -> bool:
    """Whether every product has a result, and the scan only tries to improve some of them."""
    return p.discovery_done and p.scanned >= p.discovered and p.second_look > 0


def still_going(progress: ScanProgress) -> str:
    """What the scan does while a website is out of reach."""
    if in_second_look(progress):
        products = plural(progress.second_look, "uncertain product")
        return f"Every product has been searched. Only {products} may still get a better result."
    if progress.state is not ScanState.RUNNING:
        return "Nothing else is left to do until then."
    site = site_away(progress)
    if site in ("eBay", "Google") and progress.discovery_done:
        return f"The search on Amazon goes on meanwhile. Only uncertain products need {site}."
    if site == "eBay":
        return "Products that are already read are still searched meanwhile."
    if site == "Amazon":
        return (
            "Uncertain products are looked up on eBay and Google meanwhile."
            if progress.discovery_done
            else "The rest of the store is still read meanwhile."
        )
    return "Everything else continues meanwhile."


def eta(progress: ScanProgress | None, *, more_queued: bool = False) -> str:
    if progress is None or progress.state is not ScanState.RUNNING:
        return "–"
    if progress.eta_seconds is None:
        return "Calculating"
    if more_queued:  # nobody knows yet how large the next stores are, so this is a lower limit
        return f"Over {duration(max(progress.eta_seconds, 60))}"
    return duration(progress.eta_seconds)


def status_label(row: ResultRow) -> str:
    if row.decision is Decision.APPROVED:
        return "Approved"
    if row.decision is Decision.REJECTED:
        return "Rejected"
    if row.status is MatchStatus.NOT_FOUND and not row.searched:
        return "Not Searched"
    return row.status.label


def parse_inputs(raw: str) -> tuple[list[str], str | None]:
    """Split pasted text into stores. Returns them and, if one is unusable, an error to show.

    This only catches obvious slips. The eBay provider does the real reading.
    """
    inputs: list[str] = []
    for token in re.split(r"[\s,;]+", raw.strip()):
        if not token or token in inputs:
            continue
        looks_like_url = (
            "/" in token or token.lower().startswith("www.") or "ebay." in token.lower()
        )
        if looks_like_url:
            host = (
                urlsplit(token if "://" in token else f"https://{token}").hostname or ""
            ).lower()
            if not _EBAY_HOST.fullmatch(host):
                return (
                    [],
                    f"{host or token} is not an eBay address. Paste an eBay.de store link.",
                )
        elif not _SELLER.fullmatch(token):
            return [], f"“{token}” is not a valid eBay seller name."
        inputs.append(token)
    if not inputs:
        return [], "Paste an eBay.de store link or a seller name first."
    return inputs, None


def export_name(
    labels: list[str],
    fmt: ExportFormat,
    *,
    demo: bool,
    new: bool = False,
    today: datetime | None = None,
) -> str:
    """``new`` marks a file that leaves out links from earlier exports."""
    scope = labels[0] if len(labels) == 1 else f"{len(labels)}-stores"
    scope = re.sub(r"[^A-Za-z0-9._-]+", "-", PurePath(scope).stem).strip("-.") or "store"
    kind = "asins" if fmt is ExportFormat.ASIN else "amazon-links"
    suffix = "csv" if fmt is ExportFormat.CSV else "txt"
    day = (today or datetime.now()).strftime("%Y-%m-%d")
    return f"{'DEMO-' if demo else ''}{'new-' if new else ''}{kind}-{scope}-{day}.{suffix}"
