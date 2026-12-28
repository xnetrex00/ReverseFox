"""In-memory ScanController for UI development and tests. Every product in here is invented."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageDraw

from sourcefinder.config import AppConfig
from sourcefinder.identifiers import asin_from_url, normalize_asin
from sourcefinder.models import (
    Candidate,
    Decision,
    Evidence,
    ExportFormat,
    ExportReport,
    Issue,
    Listing,
    MatchResult,
    MatchStatus,
    Partition,
    PartitionStatus,
    ProviderStatus,
    QueueReport,
    ResultQuery,
    ResultRow,
    ResultView,
    ReviewItem,
    ScanProgress,
    ScanState,
    ScanSummary,
    SearchMode,
    Source,
    Usage,
    Verdict,
)
from sourcefinder.ui.services import Services

BRANDS = (
    "Nordholt",
    "Velmora",
    "Kastner & Rau",
    "Tervik",
    "Ostfalk",
    "Lumenta",
    "Brixen",
    "Halvard",
)
PRODUCTS = (
    ("Thermobecher Edelstahl", "Thermobecher aus Edelstahl, auslaufsicher", ("350 ml", "500 ml")),
    ("LED Schreibtischlampe dimmbar", "LED-Schreibtischlampe, dimmbar mit USB", ("8 W", "12 W")),
    ("Bit-Set Schraubendreher", "Schraubendreher-Bit-Set mit Halter", ("32-teilig", "64-teilig")),
    ("Mikrofasertücher", "Mikrofasertuch Reinigungstücher", ("10er Pack", "20er Pack")),
    ("Gartenschere Bypass", "Bypass-Gartenschere, geschmiedet", ("21 cm", "23 cm")),
    ("Laptop Rucksack wasserdicht", "Laptop-Rucksack, wasserabweisend", ("15,6 Zoll", "17,3 Zoll")),
)
COLORS = ("schwarz", "weiß", "anthrazit", "dunkelblau", "grün")


@dataclass
class FakeScan:
    scan_id: int
    label: str
    total: int
    demo: bool
    state: ScanState = ScanState.QUEUED
    discovered: int = 0
    scanned: int = 0
    message: str = ""
    mode: SearchMode = SearchMode.CASCADE
    issue: Issue | None = None
    unsearched: int = 0
    second_look: int = 0
    reused: int = 0
    #: How many of the links an earlier scan's export contained.
    exported: int = 0
    outdated: bool = False
    resumes_at: datetime | None = None
    truncated: bool = False
    created: datetime = field(default_factory=lambda: datetime.now().astimezone())
    statuses: list[MatchStatus] = field(default_factory=list)

    def status(self, index: int) -> MatchStatus:
        value = (index * 7919 + self.scan_id * 31) % 100
        if value < 62:
            return MatchStatus.EXACT
        if value < 71:
            return MatchStatus.REVIEW
        return MatchStatus.NOT_FOUND if value < 99 else MatchStatus.ERROR


class FakeController:
    def __init__(self, *, rate: int = 400, configured: bool = True, latency: float = 0.0) -> None:
        self.rate, self.configured, self.latency = rate, configured, latency
        self.calls: list[tuple[object, ...]] = []
        self.config: AppConfig | None = None
        self.report: QueueReport | None = None
        self.decisions: dict[str, tuple[Decision, str]] = {}
        self.bulk: dict[float, list[str]] = {}
        self._scans: dict[int, FakeScan] = {}
        self._subscribers: list[Callable[[ScanProgress], None]] = []
        self._lock = threading.RLock()
        self._closing = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # building scenarios

    def add(self, label: str, total: int, scanned: int | None = None, **values: object) -> int:
        with self._lock:
            scan = FakeScan(
                max(self._scans, default=0) + 1, label, total, bool(values.pop("demo", False))
            )
            scan.discovered = total
            scan.scanned = total if scanned is None else scanned
            scan.state = ScanState.COMPLETED
            for name, value in values.items():
                setattr(scan, name, value)
            scan.statuses = [scan.status(index) for index in range(scan.scanned)]
            self._scans[scan.scan_id] = scan
            return scan.scan_id

    def set(self, scan_id: int, **values: object) -> None:
        with self._lock:
            for name, value in values.items():
                setattr(self._scans[scan_id], name, value)
        self._notify()

    def _run(self) -> None:
        while not self._closing.wait(0.05):
            with self._lock:
                active = [
                    s
                    for s in self._scans.values()
                    if s.state in (ScanState.QUEUED, ScanState.RUNNING)
                ]
                if not active or not self.rate:  # rate 0: everything stays as it was set
                    continue
                scan = active[0]
                scan.state = ScanState.RUNNING
                scan.discovered = min(scan.discovered + self.rate // 4, scan.total)
                before = scan.scanned
                scan.scanned = min(scan.scanned + max(self.rate // 20, 1), scan.discovered)
                scan.statuses += [scan.status(index) for index in range(before, scan.scanned)]
                if scan.scanned >= scan.total:
                    scan.state = ScanState.COMPLETED
            self._notify()

    def _notify(self) -> None:
        for callback in list(self._subscribers):
            progress = self.progress()
            callback(progress or ScanProgress(0, ScanState.COMPLETED))

    # commands

    def start(
        self,
        inputs: Sequence[str],
        *,
        demo: bool = False,
        mode: SearchMode = SearchMode.CASCADE,
        full: bool = False,
    ) -> list[int]:
        self.calls.append(("start", tuple(inputs), demo, mode, *(["full"] if full else [])))
        ids = []
        for value in inputs:
            label = value.rstrip("/").split("/")[-1]
            scan_id = self.add(
                label, 480, 0, demo=demo, mode=mode, state=ScanState.QUEUED, discovered=0
            )
            ids.append(scan_id)
        self._notify()
        return ids

    def _change(self, states: tuple[ScanState, ...], to: ScanState) -> None:
        with self._lock:
            for scan in self._scans.values():
                if scan.state in states:
                    scan.state, scan.issue, scan.message = to, None, ""
        self._notify()

    def pause(self) -> None:
        self.calls.append(("pause",))
        self._change((ScanState.RUNNING, ScanState.QUEUED, ScanState.WAITING), ScanState.PAUSED)

    def resume(self, scan_ids: Sequence[int] | None = None) -> None:
        self.calls.append(("resume", tuple(scan_ids) if scan_ids is not None else None))
        with self._lock:
            for scan in self._scans.values():
                if scan.state is ScanState.PAUSED or (scan_ids and scan.scan_id in scan_ids):
                    scan.state, scan.issue, scan.message = ScanState.QUEUED, None, ""
        self._notify()

    def stop(self) -> None:
        self.calls.append(("stop",))
        self._change(
            (ScanState.RUNNING, ScanState.QUEUED, ScanState.PAUSED, ScanState.WAITING),
            ScanState.STOPPED,
        )

    def drop(self, scan_id: int) -> None:
        self.calls.append(("drop", scan_id))
        with self._lock:
            assert self._scans[scan_id].state is ScanState.QUEUED
            del self._scans[scan_id]
            if self.report is not None:
                left = tuple(i for i in self.report.scan_ids if i != scan_id)
                self.report = replace(self.report, scan_ids=left)
        self._notify()

    def retry_failed(self, scan_id: int) -> int:
        self.calls.append(("retry_failed", scan_id))
        with self._lock:
            scan = self._scans[scan_id]
            failed = scan.statuses.count(MatchStatus.ERROR)
            scan.statuses = [
                MatchStatus.EXACT if s is MatchStatus.ERROR else s for s in scan.statuses
            ]
        self._notify()
        return failed

    def _asins(self, listing_id: str) -> set[str]:
        scan_id = int(listing_id.split("-")[0])
        item = self.detail(scan_id, listing_id)
        assert item is not None
        found = {c.asin for c in item.result.alternatives}
        return found | ({item.result.candidate.asin} if item.result.candidate else set())

    def approve(self, listing_id: str, asin: str) -> None:
        self.calls.append(("approve", listing_id, asin))
        if asin not in self._asins(listing_id):
            raise ValueError(asin)
        self.decisions[listing_id] = (Decision.APPROVED, asin)

    def assign(self, listing_id: str, link: str) -> None:
        self.calls.append(("assign", listing_id, link))
        asin = normalize_asin(link) or asin_from_url(link)
        if asin is None:
            raise ValueError("This is not an Amazon.de product link.")
        self.decisions[listing_id] = (Decision.APPROVED, asin)

    def skip(self, listing_id: str) -> None:
        self.calls.append(("skip", listing_id))
        self.decisions[listing_id] = (Decision.REJECTED, "")

    def reject(self, listing_id: str, asin: str) -> None:
        self.calls.append(("reject", listing_id, asin))
        self.decisions[listing_id] = (Decision.REJECTED, asin)

    def clear_decision(self, listing_id: str) -> None:
        self.calls.append(("clear_decision", listing_id))
        self.decisions.pop(listing_id, None)

    def decide_all(
        self, scan_ids: Sequence[int] | None, decision: Decision, before: float
    ) -> tuple[int, float]:
        self.calls.append(("decide_all", decision))
        query = ResultQuery(tuple(scan_ids or ()), ResultView.REVIEW)
        rows = self.results(query, 0, self.result_count(query))
        self.bulk[before] = [row.listing_id for row in rows]
        for row in rows:
            self.decisions[row.listing_id] = (decision, row.asin or "")
        return len(rows), before

    def undo_all(self, key: float) -> int:
        self.calls.append(("undo_all", key))
        return sum(self.decisions.pop(i, None) is not None for i in self.bulk.pop(key))

    def remove(self, scan_id: int) -> None:
        self.calls.append(("remove", scan_id))
        with self._lock:
            if self._scans[scan_id].state.is_active:
                raise ValueError("The scan is still active.")
            del self._scans[scan_id]
        self._notify()

    def apply_config(self, config: AppConfig) -> None:
        self.calls.append(("apply_config",))
        self.config = config

    # queries

    def queue_report(self) -> QueueReport | None:
        return self.report

    def _selected(self, scan_ids: Sequence[int] | None) -> list[FakeScan]:
        if scan_ids is None:
            return [scan for scan in self._scans.values() if not scan.demo]
        return [self._scans[i] for i in sorted(scan_ids) if i in self._scans]

    def scans(self) -> list[ScanSummary]:
        with self._lock:
            return [
                ScanSummary(
                    scan_id=s.scan_id,
                    source=Source.DEMO if s.demo else Source.EBAY,
                    mode=s.mode,
                    input_text=s.label,
                    label=s.label,
                    demo=s.demo,
                    created_at=s.created,
                    updated_at=s.created,
                    progress=self._progress([s]),
                    outdated=s.outdated,
                )
                for s in sorted(self._scans.values(), key=lambda s: -s.scan_id)
            ]

    def _progress(self, scans: list[FakeScan]) -> ScanProgress:
        order = [ScanState.RUNNING, ScanState.WAITING, ScanState.PAUSED, ScanState.QUEUED]
        lead = next((s for state in order for s in scans if s.state is state), scans[-1])
        links = {asin for s in scans for asin in self._link_asins(s)}
        left = sum(s.total - s.scanned for s in scans)
        return ScanProgress(
            scan_id=lead.scan_id,
            state=lead.state,
            seller=lead.label,
            demo=lead.demo,
            discovered=sum(s.discovered for s in scans),
            scanned=sum(s.scanned for s in scans),
            matches=sum(self._count(s, ResultView.LINKS) for s in scans),
            review=sum(self._count(s, ResultView.REVIEW) for s in scans),
            errors=sum(self._count(s, ResultView.ERROR) for s in scans),
            unique_links=len(links),
            eta_seconds=left / self.rate if self.rate and lead.scanned > 40 else None,
            discovery_done=all(s.discovered >= s.total for s in scans),
            coverage_complete=not any(s.truncated for s in scans),
            message=lead.message,
            issue=lead.issue,
            resumes_at=lead.resumes_at,
            unsearched=sum(s.unsearched for s in scans),
            second_look=sum(s.second_look for s in scans),
            reused=sum(s.reused for s in scans),
            new_links=max(len(links) - sum(s.exported for s in scans), 0),
        )

    def progress(self, scan_ids: Sequence[int] | None = None) -> ScanProgress | None:
        with self._lock:
            scans = self._selected(scan_ids)
            return self._progress(scans) if scans else None

    def partitions(self, scan_id: int) -> list[Partition]:
        cut = (
            PartitionStatus.TRUNCATED
            if self._scans[scan_id].truncated
            else PartitionStatus.COMPLETE
        )
        return [
            Partition("Werkzeug, 0–10 EUR", PartitionStatus.COMPLETE, 6200, 6200),
            Partition(
                "Werkzeug, 10–20 EUR",
                cut,
                12400,
                10000 if self._scans[scan_id].truncated else 12400,
            ),
            Partition("Haushalt", PartitionStatus.COMPLETE, 3150, 3150),
        ]

    def _asin(self, scan: FakeScan, index: int) -> str:
        return (
            f"B0DEMO{(index * 13 // 14) % 10000:04d}"
            if scan.total <= 9000
            else f"B0D{index * 13 // 14:07d}"
        )

    def _keep(self, scan: FakeScan, index: int, view: ResultView) -> bool:
        if view is ResultView.ALL:
            return True
        status = scan.statuses[index]
        decision = self.decisions.get(f"{scan.scan_id}-{index}", (Decision.NONE, ""))[0]
        if view is ResultView.LINKS:
            exact = status is MatchStatus.EXACT and decision is not Decision.REJECTED
            return exact or decision is Decision.APPROVED
        if view is ResultView.OPEN:
            open_ = status in (MatchStatus.REVIEW, MatchStatus.NOT_FOUND)
            return open_ and decision is Decision.NONE
        if view is ResultView.REVIEW:
            return status is MatchStatus.REVIEW and decision is Decision.NONE
        return status.value == view.value and decision is not Decision.APPROVED

    def _count(self, scan: FakeScan, view: ResultView) -> int:
        return len(self._indexes(scan, view))

    def _indexes(self, scan: FakeScan, view: ResultView) -> Sequence[int]:
        if view is ResultView.ALL:
            return range(len(scan.statuses))
        return [index for index in range(len(scan.statuses)) if self._keep(scan, index, view)]

    def _link_asins(self, scan: FakeScan) -> list[str]:
        asins = (
            self.decisions.get(f"{scan.scan_id}-{i}", (Decision.NONE, ""))[1] or self._asin(scan, i)
            for i in self._indexes(scan, ResultView.LINKS)
        )
        return list(dict.fromkeys(asins))

    def result_count(self, query: ResultQuery) -> int:
        with self._lock:
            return sum(self._count(scan, query.view) for scan in self._selected(query.scan_ids))

    def results(self, query: ResultQuery, offset: int = 0, limit: int = 200) -> list[ResultRow]:
        if self.latency:
            time.sleep(self.latency)
        with self._lock:
            if query.sort == "confidence":
                rows = [
                    self._row(s, i)
                    for s in self._selected(query.scan_ids)
                    for i in self._indexes(s, query.view)
                ]
                rows.sort(
                    key=lambda row: (
                        -row.confidence if query.descending else row.confidence,
                        row.row_id,
                    )
                )
                return rows[offset : offset + limit]
            found: list[ResultRow] = []
            for scan in self._selected(query.scan_ids):
                indexes = self._indexes(scan, query.view)
                part = indexes[offset : offset + limit - len(found)]
                found += [self._row(scan, index) for index in part]
                offset = max(offset - len(indexes), 0)
                if len(found) >= limit:
                    break
            return found

    def _parts(self, scan: FakeScan, index: int) -> tuple[str, str, str, str, str]:
        ebay, amazon, sizes = PRODUCTS[index % len(PRODUCTS)]
        return (
            BRANDS[(index // 3) % len(BRANDS)],
            ebay,
            amazon,
            sizes[index % 2],
            COLORS[index % len(COLORS)],
        )

    def _row(self, scan: FakeScan, index: int) -> ResultRow:
        brand, ebay, amazon, size, color = self._parts(scan, index)
        status = scan.statuses[index]
        listing_id = f"{scan.scan_id}-{index}"
        decision, chosen = self.decisions.get(listing_id, (Decision.NONE, ""))
        found = status in (MatchStatus.EXACT, MatchStatus.REVIEW)
        asin = chosen or (self._asin(scan, index) if found else None)
        confidence = 0.0
        if found:
            confidence = 92 + index % 8 if status is MatchStatus.EXACT else 58 + index * 5 % 31
        return ResultRow(
            row_id=scan.scan_id * 1_000_000 + index,
            scan_id=scan.scan_id,
            listing_id=listing_id,
            ebay_title=f"{brand} {ebay} {size} {color} NEU & OVP Blitzversand",
            ebay_url=f"https://www.ebay.de/itm/{100000000000 + index}",
            asin=asin,
            amazon_title=f"{brand} {amazon}, {size}, {color}" if found else None,
            amazon_url=f"https://www.amazon.de/dp/{asin}" if asin else None,
            confidence=confidence,
            status=status,
            decision=decision,
            error="The image could not be read." if status is MatchStatus.ERROR else None,
        )

    def detail(self, scan_id: int, listing_id: str) -> ReviewItem | None:
        with self._lock:
            index = int(listing_id.split("-")[1])
            scan = self._scans.get(scan_id)
            if scan is None or index >= len(scan.statuses):
                return None
            row = self._row(scan, index)
            brand, _ebay, amazon, size, color = self._parts(scan, index)
        pack = 10 if index % 2 == 0 else 20
        listing = Listing(
            listing_id,
            scan.label,
            row.ebay_title,
            row.ebay_url,
            image_urls=(f"demo://product/{index % 6}/{COLORS.index(color)}",),
            gtins=("4006381333931",),
            brand=brand,
            model=f"NX-{200 + index % 50}",
            color=color,
            size=size,
            quantity=pack,
            enriched=True,
        )
        if row.asin is None:
            return ReviewItem(row, listing, MatchResult(listing_id, row.status, error=row.error))
        others = tuple(
            Candidate(
                f"{self._asin(scan, index)[:-1]}{letter}",
                f"{brand} {amazon}, {size}, {other}",
                image_urls=(f"demo://product/{index % 6}/{COLORS.index(other)}",),
                brand=brand,
                model=f"NX-{200 + index % 50}",
                color=other,
                size=size,
                quantity=pack,
                source="fake",
            )
            for letter, other in zip("XY", [c for c in COLORS if c != color], strict=False)
        )
        candidate = Candidate(
            self._asin(scan, index),
            f"{brand} {amazon}, {size}, {color}",
            image_urls=(f"demo://product/{index % 6}/{COLORS.index(color)}",),
            gtins=("4006381333931",) if row.status is MatchStatus.EXACT else (),
            brand=brand,
            model=listing.model if row.status is MatchStatus.EXACT else None,
            color=color,
            size=size,
            quantity=pack if row.status is MatchStatus.EXACT else None,
            source="fake",
        )
        evidence = (
            Evidence("Brand", 1.0, Verdict.SUPPORT, f"Both name {brand}"),
            Evidence("Title", 0.84, Verdict.SUPPORT, "84% of the important words agree"),
            Evidence("Images", 0.91, Verdict.SUPPORT, "Main images are nearly identical"),
            Evidence(
                "Pack quantity",
                None,
                Verdict.NEUTRAL,
                f"eBay says {pack}, Amazon does not state it",
            ),
        )
        if row.status is MatchStatus.EXACT:
            evidence = (
                Evidence("GTIN", 1.0, Verdict.SUPPORT, "4006381333931 on both sides"),
                *evidence[:3],
            )
        return ReviewItem(
            row,
            listing,
            MatchResult(listing_id, row.status, row.confidence, candidate, evidence, others),
        )

    def links(self, scan_ids: Sequence[int] | None = None) -> list[str]:
        with self._lock:
            asins = dict.fromkeys(a for s in self._selected(scan_ids) for a in self._link_asins(s))
        return [f"https://www.amazon.de/dp/{asin}" for asin in asins]

    def export(
        self,
        path: str | Path,
        fmt: ExportFormat = ExportFormat.CSV,
        header: bool = False,
        scan_ids: Sequence[int] | None = None,
        only_new: bool = False,
    ) -> ExportReport:
        self.calls.append(
            ("export", str(path), fmt, header, tuple(scan_ids) if scan_ids is not None else None)
        )
        links = self.links(scan_ids)
        with self._lock:
            before = sum(s.exported for s in self._selected(scan_ids)) if only_new else 0
        links = links[before:]
        lines = [link.rsplit("/", 1)[1] for link in links] if fmt is ExportFormat.ASIN else links
        if header and fmt is ExportFormat.CSV:
            lines = ["amazon_url", *lines]
        Path(path).write_text("".join(f"{line}\n" for line in lines), "utf-8")
        with self._lock:
            pending = sum(self._count(s, ResultView.REVIEW) for s in self._selected(scan_ids))
        return ExportReport(str(path), len(links), pending_review=pending, exported_before=before)

    def usage(self) -> list[Usage]:
        reset = datetime.now().astimezone() + timedelta(hours=9)
        return [
            Usage("ebay", requests=214, limit=5000, resets_at=reset),
            Usage("keepa", requests=96, tokens=1430, tokens_left=870, refill_per_minute=20),
        ]

    def provider_status(self) -> list[ProviderStatus]:
        return [
            ProviderStatus(
                "ebay", "ebay", self.configured, "" if self.configured else "No credentials saved"
            ),
            ProviderStatus(
                "keepa", "amazon", self.configured, "" if self.configured else "No API key saved"
            ),
            ProviderStatus("serpapi", "visual", False, "Optional"),
        ]

    def subscribe(self, callback: Callable[[ScanProgress], None]) -> Callable[[], None]:
        self._subscribers.append(callback)
        return lambda: self._subscribers.remove(callback) if callback in self._subscribers else None

    def shutdown(self, timeout: float = 5.0) -> None:
        self.calls.append(("shutdown",))
        self._closing.set()
        self._thread.join(timeout)


class FakeFetcher:
    """Draws a simple product for ``demo://product/<kind>/<color>``."""

    TINTS = ("#2b2e33", "#d9dcdf", "#565d64", "#2c4a78", "#3f7a52")

    async def fetch(self, url: str) -> bytes | None:
        if not url.startswith("demo://"):
            return None
        kind, tint = (int(part) for part in url.split("/")[-2:])
        image = Image.new("RGB", (400, 400), "#ffffff")
        draw = ImageDraw.Draw(image)
        color = self.TINTS[tint]
        shapes = (
            lambda: draw.rounded_rectangle((140, 70, 260, 340), 26, fill=color),
            lambda: (
                draw.rectangle((190, 120, 206, 330), fill=color),
                draw.pieslice((110, 60, 290, 200), 180, 360, fill=color),
            ),
            lambda: [
                draw.rounded_rectangle((70 + 45 * i, 120, 100 + 45 * i, 290), 8, fill=color)
                for i in range(6)
            ],
            lambda: [
                draw.rectangle((90 + 8 * i, 250 - 28 * i, 310 - 8 * i, 272 - 28 * i), fill=color)
                for i in range(6)
            ],
            lambda: (
                draw.line((120, 320, 270, 90), color, 26),
                draw.line((270, 320, 130, 90), color, 26),
            ),
            lambda: draw.rounded_rectangle((105, 80, 295, 330), 46, fill=color),
        )
        shapes[kind]()
        buffer = BytesIO()
        image.save(buffer, "PNG")
        return buffer.getvalue()

    async def aclose(self) -> None:
        return None


@dataclass
class FakeReport:
    text: str
    archive: Path


def fake_self_test(
    shop: str, config: AppConfig, progress: Callable[[str, float], None], cancel: threading.Event
) -> FakeReport:
    """Goes through ten invented steps. A shop named "endless" runs until it is cancelled."""
    if shop == "busy":
        raise ValueError("Stop the running scan first.")
    step = 0
    while not cancel.wait(0.01) and (step < 10 or shop == "endless"):
        step += 1
        progress(f"Image Search: {step} of 10 products", min(step / 10, 1.0))
    end = "cancelled" if cancel.is_set() else "finished"
    return FakeReport(f"Invented report for {shop}, {end}\n", Path("/tmp/self-test.zip"))


def fake_services(**changes: object) -> Services:
    def links(listing: Listing) -> list[tuple[str, str]]:
        return [
            (
                "Google Lens",
                "https://lens.google.com/uploadbyurl?url=" + quote(listing.image_urls[0]),
            ),
            ("Amazon.de", "https://www.amazon.de/s?k=" + quote(listing.title)),
        ]

    values = {
        "fetcher": FakeFetcher(),
        "search_links": links,
        "copied_asin": asin_from_url,
        "self_test": fake_self_test,
        "save_log": lambda config: Path("log.zip"),
    }
    return Services(**{**values, **changes})  # type: ignore[arg-type]
