"""The list of all stores with their progress: open one, or go on with one that is unfinished."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFont, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from sourcefinder.models import Issue, QueueReport, ScanProgress, ScanState, ScanSummary
from sourcefinder.ui import theme
from sourcefinder.ui.text import (
    STATE_LABELS,
    duration,
    moment,
    number,
    plural,
    scan_name,
    stamp,
    store_key,
)
from sourcefinder.ui.widgets import OutcomeBar, button, icon_button, label, set_tone


def percent(progress: ScanProgress) -> int | None:
    """How much of the store is done. None until its size is known, so that it never drops."""
    if not progress.discovery_done or not progress.discovered:
        return None
    return 100 * progress.scanned // progress.discovered


def can_resume(scan: ScanSummary) -> bool:
    """Whether the store is unfinished and goes on if the user wants it to."""
    # A wrong link stays wrong.
    return scan.progress.state.is_resumable and scan.progress.issue is not Issue.INVALID_STORE


def unfinished_scan(text: str, scans: Sequence[ScanSummary]) -> ScanSummary | None:
    """The unfinished scan of the store that the user has entered, if its latest one is."""
    wanted = store_key(text)
    for scan in scans:  # newest first
        if scan.demo or scan.outdated or wanted is None:
            continue
        if wanted in (store_key(scan.input_text), ("seller", scan.label.lower())):
            return scan if can_resume(scan) or scan.progress.state.is_active else None
    return None


def store_state(scan: ScanSummary) -> tuple[str, str]:
    """What a store is doing, in a few words, and the tone to show it in."""
    p, last = scan.progress, stamp(scan.updated_at)
    match p.state:
        case ScanState.RUNNING if not p.discovery_done:
            return "Reading the store", ""
        case ScanState.RUNNING if p.eta_seconds is not None:
            return f"Scanning, {duration(p.eta_seconds)} left", ""
        case ScanState.WAITING if p.resumes_at is not None:
            return f"Waiting, next try {moment(p.resumes_at)}", "warn"
        case ScanState.QUEUED if p.issue is Issue.BLOCKED:
            return "Waiting for a blocked website", "warn"
        case ScanState.QUEUED if p.message:
            return "Failed, tried again later", "warn"
        case ScanState.QUEUED if p.discovered:
            return "Continues later", "muted"
        case ScanState.QUEUED:
            return STATE_LABELS[p.state], "muted"
        case ScanState.STOPPED | ScanState.INTERRUPTED:
            return f"Stopped, {last}", "muted"
        case ScanState.FAILED if p.issue is Issue.INVALID_STORE:
            return "Not found on eBay", "bad"
        case ScanState.FAILED:
            return f"Failed, {last}", "bad"
        case ScanState.COMPLETED if p.unsearched:
            return f"Done, {plural(p.unsearched, 'product')} not searched", "warn"
        case ScanState.COMPLETED if p.coverage_complete is False:
            return "Done, store not read in full", "warn"
        case ScanState.COMPLETED:
            return f"Done, {last}", "muted"
        case _:
            return STATE_LABELS[p.state], "warn" if p.state is ScanState.PAUSED else ""


def _amounts(p: ScanProgress) -> str:
    if not p.discovered:
        return "No products found yet" if p.state is not ScanState.COMPLETED else "No products"
    links = plural(p.unique_links, "link")
    if not p.discovery_done:
        return f"{number(p.scanned)} scanned, {number(p.discovered)} found so far, {links}"
    if p.scanned >= p.discovered:
        return f"{plural(p.discovered, 'product')}, {links}"
    return f"{number(p.scanned)} of {plural(p.discovered, 'product')}, {links}"


def _place(scan: ScanSummary) -> tuple[bool, int, float]:
    """Demo last, else: at work, waiting in line, unfinished, finished. The latest first."""
    state = scan.progress.state
    if state is ScanState.QUEUED:
        return scan.demo, 1, scan.scan_id
    group = 0 if state.is_active else 2 if can_resume(scan) else 3
    return scan.demo, group, -scan.updated_at.timestamp()


class _Elided(QLabel):
    """One line that gives way when there is no room, so that the row always fits.

    ``text()`` stays whole, and so does what a screen reader gets.
    """

    def __init__(self, tone: str = "", size: int = 13, weight: QFont.Weight | None = None) -> None:
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setFont(theme.font(size, weight or QFont.Weight.Normal))
        if tone:
            self.setProperty("tone", tone)

    def show_text(self, text: str, tip: str = "") -> None:
        if text != self.text():
            self.setText(text)
        self.setToolTip(tip or text)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, _event: Any) -> None:
        area = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, area.width())
        painter = QPainter(self)
        self.style().drawItemText(
            painter,
            area,
            int(Qt.AlignmentFlag.AlignVCenter),
            self.palette(),
            self.isEnabled(),
            text,
            self.foregroundRole(),
        )


class StoreRow(QFrame):
    """One store. A click, Enter or Space opens it; the button does what its state calls for."""

    opened = Signal(int)
    resumed = Signal(int)
    paused = Signal()
    removed = Signal(int)

    def __init__(self, scan: ScanSummary) -> None:
        super().__init__()
        self.scan_id = scan.scan_id
        self.setProperty("role", "store")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name = _Elided(size=14, weight=QFont.Weight.DemiBold)
        self.amounts = _Elided("muted", 12)
        self.share = label("", size=13, bold=True)
        self.share.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.share.setFixedWidth(46)
        self.bar = OutcomeBar()
        self.bar.setFixedHeight(8)
        self.bar.setMinimumWidth(90)
        self.state = _Elided("muted", 12)
        self.resume = button("Resume Scan", lambda: self.resumed.emit(self.scan_id))
        self.pause = button("Pause Scan", self.paused.emit)
        self.remove = icon_button("close", f"Remove {scan_name(scan)} from the queue")
        self.remove.clicked.connect(lambda _checked=False: self.removed.emit(self.scan_id))

        names = QVBoxLayout()
        names.setSpacing(3)
        names.addWidget(self.name)
        names.addWidget(self.amounts)
        progress = QHBoxLayout()
        progress.setSpacing(6)
        progress.addWidget(self.bar, 1)
        progress.addWidget(self.share)
        middle = QVBoxLayout()
        middle.setSpacing(3)
        middle.addLayout(progress)
        middle.addWidget(self.state)
        self.controls = QWidget()
        self.controls.setFixedSize(124, 36)  # every row is equally high, whatever its button
        self.controls.setCursor(Qt.CursorShape.ArrowCursor)
        end = QHBoxLayout(self.controls)
        end.setContentsMargins(0, 0, 0, 0)
        end.addStretch(1)
        for widget in (self.resume, self.pause, self.remove):
            end.addWidget(widget)
        line = QHBoxLayout(self)
        line.setContentsMargins(16, 12, 14, 12)
        line.setSpacing(20)
        line.addLayout(names, 5)
        line.addLayout(middle, 4)
        line.addWidget(self.controls)
        self.show_scan(scan)

    def show_scan(self, scan: ScanSummary) -> None:
        p, name = scan.progress, scan_name(scan)
        state, tone = store_state(scan)
        share = percent(p)
        self.name.show_text(name)
        self.amounts.show_text(_amounts(p))
        self.state.show_text(state, p.message)
        set_tone(self.state, tone)
        self.share.setText("" if share is None else f"{share}%")
        self.bar.set_counts(
            0 if share is None else p.discovered,
            p.matches,
            p.review,
            max(p.scanned - p.matches - p.review - p.errors, 0),
            p.errors,
        )
        self.resume.setVisible(can_resume(scan))
        self.pause.setVisible(p.state in (ScanState.RUNNING, ScanState.WAITING))
        self.remove.setVisible(p.state is ScanState.QUEUED)
        self.setAccessibleName(", ".join(filter(None, (name, self.share.text(), state))))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        inside = self.rect().contains(event.position().toPoint())
        if event.button() is Qt.MouseButton.LeftButton and inside:
            self.opened.emit(self.scan_id)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.opened.emit(self.scan_id)
        else:
            super().keyPressEvent(event)


class StoresPage(QWidget):
    """Every store once, with its latest scan."""

    opened = Signal(int)
    resumed = Signal(int)
    paused = Signal()
    removed = Signal(int)
    closed = Signal()
    folder_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.rows: dict[int, StoreRow] = {}
        self.heading = label("Stores", size=16, bold=True)
        self.summary = label("", "muted")
        self.back = button("Back to Results", self.closed.emit)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 24, 0)
        head.setSpacing(12)
        head.addWidget(self.heading)
        head.addWidget(self.summary, 1)
        head.addWidget(self.back)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        content = QWidget()
        self._list = QVBoxLayout(content)
        self._list.setContentsMargins(0, 0, 24, 0)
        self._list.setSpacing(8)
        self._list.addStretch(1)
        self.area.setWidget(content)
        self.file = label("", "muted", wrap=True)
        self.folder = button("Show in Folder", self.folder_requested.emit)
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 24, 0)
        foot.setSpacing(8)
        foot.addWidget(self.file, 1)
        foot.addWidget(self.folder)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 14, 0, 16)
        layout.setSpacing(14)
        layout.addLayout(head)
        layout.addWidget(self.area, 1)
        layout.addLayout(foot)

    def show_stores(
        self, scans: Sequence[ScanSummary], report: QueueReport | None, *, sort: bool = False
    ) -> None:
        """``sort`` puts them in order again. Else rows stay where the user is looking at them."""
        shown = {scan.scan_id: scan for scan in scans if not scan.outdated}
        if sort or shown.keys() != self.rows.keys():
            self._arrange(sorted(shown.values(), key=_place))
        for scan_id, scan in shown.items():
            self.rows[scan_id].show_scan(scan)
        left = sum(can_resume(s) or s.progress.state.is_active for s in shown.values())
        done = f", {number(left)} not finished" if left else ""
        self.summary.setText(plural(len(shown), "store") + done)
        self._show_file(report)

    def _arrange(self, scans: Sequence[ScanSummary]) -> None:
        for scan_id in self.rows.keys() - {scan.scan_id for scan in scans}:
            row = self.rows.pop(scan_id)
            self._list.removeWidget(row)
            row.hide()
            row.deleteLater()
        before: QWidget = self.back
        for place, scan in enumerate(scans):
            row = self.rows.get(scan.scan_id) or self._new_row(scan)
            self._list.insertWidget(place, row)
            QWidget.setTabOrder(before, row)
            for control in (row.resume, row.pause, row.remove):
                QWidget.setTabOrder(row, control)
            before = row

    def _new_row(self, scan: ScanSummary) -> StoreRow:
        row = self.rows[scan.scan_id] = StoreRow(scan)
        row.opened.connect(self.opened)
        row.resumed.connect(self.resumed)
        row.paused.connect(self.paused)
        row.removed.connect(self.removed)
        return row

    def _show_file(self, report: QueueReport | None) -> None:
        text, path = "", report.path if report is not None else None
        if report is not None and report.error:
            text = f"The CSV could not be saved. {report.error}"
        elif report is not None and path:
            saved = "saved" if report.finished_at is not None else "saved so far"
            text = f"{plural(report.links, 'link')} {saved} in {Path(path).name}"
        self.file.setText(text)
        set_tone(self.file, "bad" if report is not None and report.error else "muted")
        self.file.setVisible(bool(text))
        self.folder.setVisible(bool(path))

    def focus_first(self) -> None:
        """For the keyboard: Enter opens the first store, Tab leads to its button."""
        first = min(self.rows.values(), key=self._list.indexOf, default=None)
        if first is not None:
            first.setFocus()
