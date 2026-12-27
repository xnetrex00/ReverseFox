"""The stores of the current queue: which are done, which one runs, which are still to come."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sourcefinder.models import Issue, QueueReport, ScanState, ScanSummary
from sourcefinder.ui.text import STATE_LABELS, moment, number, plural, scan_name
from sourcefinder.ui.widgets import button, icon_button, label, resize_on_screen, set_tone

#: Sellers can have long names. The status is shown in full first, the name gets what is left.
NAME_WIDTH = 160


def store_state(scan: ScanSummary) -> tuple[str, str]:
    """What a store in the queue is doing, in a few words, and the tone to show it in."""
    p = scan.progress
    match p.state:
        case ScanState.RUNNING if p.discovery_done and p.discovered:
            return f"Scanning, {100 * p.scanned // p.discovered}%", ""
        case ScanState.RUNNING:
            return "Reading the store", ""
        case ScanState.WAITING if p.resumes_at is not None:
            return f"Waiting, next try {moment(p.resumes_at)}", "warn"
        case ScanState.QUEUED if p.issue is Issue.BLOCKED:
            return "Waiting for a blocked website", "warn"
        case ScanState.QUEUED if p.message:
            return "Failed, tried again later", "warn"
        case ScanState.QUEUED:
            return STATE_LABELS[p.state], "muted"
        case ScanState.FAILED if p.issue is Issue.INVALID_STORE:
            return "Not found on eBay", "bad"
        case ScanState.FAILED:
            return "Failed", "bad"
        case ScanState.COMPLETED if p.unsearched:
            return f"Done, {plural(p.unsearched, 'product')} not searched", "warn"
        case ScanState.COMPLETED if p.coverage_complete is False:
            return "Done, store not read in full", "warn"
        case ScanState.COMPLETED:
            return "Done", ""
        case _:
            return STATE_LABELS[p.state], "warn"


class _Elided(QLabel):
    """One line that gives way when there is no room, so that the row always fits.

    ``text()`` stays whole, and so does what a screen reader gets.
    """

    def __init__(self, wanted: int | None = None) -> None:
        """``wanted`` is the most width to ask for. None: as much as the text needs."""
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._wanted = wanted

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return hint if self._wanted is None else hint.boundedTo(QSize(self._wanted, hint.height()))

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


@dataclass(frozen=True)
class _Row:
    name: _Elided
    links: QLabel
    state: _Elided
    remove: QToolButton


class QueueDialog(QDialog):
    """Stays open next to the window and follows the scan."""

    remove_requested = Signal(int)

    def __init__(self, show_file: Callable[[str], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Queue")
        self.setMinimumWidth(560)
        resize_on_screen(self, 620, 420)
        self._ids: tuple[int, ...] = ()
        self._rows: dict[int, _Row] = {}
        self._path = ""

        self.heading = label("", size=16, bold=True)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.file = label("", "muted", wrap=True)
        self.folder = button("Show in Folder", lambda: show_file(self._path))
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addWidget(self.file, 1)
        foot.addWidget(self.folder)
        foot.addWidget(button("Close", self.accept))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)
        layout.addWidget(self.heading)
        layout.addWidget(self.area, 1)
        layout.addLayout(foot)

    def show_queue(self, report: QueueReport, scans: Sequence[ScanSummary]) -> None:
        shown = sorted((s for s in scans if s.scan_id in report.scan_ids), key=lambda s: s.scan_id)
        ids = tuple(s.scan_id for s in shown)
        if ids != self._ids or not self._rows:
            self._ids = ids
            self._build(shown)
        for scan in shown:
            row = self._rows[scan.scan_id]
            text, tone = store_state(scan)
            name = scan_name(scan)
            row.name.setText(name)
            row.name.setToolTip(name)
            row.links.setText(number(scan.progress.unique_links))
            row.state.setText(text)
            row.state.setToolTip(scan.progress.message or text)
            set_tone(row.state, tone)
            row.remove.setVisible(scan.progress.state is ScanState.QUEUED)
        over = sum(not s.progress.state.is_active for s in shown)
        self.heading.setText(f"{over} of {plural(len(shown), 'store')} finished")
        self._path = report.path or ""
        self.folder.setVisible(bool(self._path))
        if report.error:
            text = f"The CSV could not be saved. {report.error}"
        elif self._path:
            saved = "saved" if report.finished_at is not None else "saved so far"
            text = f"{plural(report.links, 'link')} {saved} in {Path(self._path).name}"
        else:
            text = ""
        self.file.setText(text)
        set_tone(self.file, "bad" if report.error else "muted")

    def _build(self, scans: Sequence[ScanSummary]) -> None:
        table = QWidget()
        grid = QGridLayout(table)
        grid.setContentsMargins(0, 0, 14, 0)
        grid.setHorizontalSpacing(20)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(0, 1)
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        grid.addWidget(label("Store", "faint", 12), 0, 0)
        grid.addWidget(label("Links", "faint", 12), 0, 1, right)
        grid.addWidget(label("Status", "faint", 12), 0, 2)
        grid.setColumnMinimumWidth(3, 34)
        self._rows = {}
        for line, scan in enumerate(scans, start=1):
            remove = icon_button("close", f"Remove {scan_name(scan)} from the queue")
            remove.clicked.connect(
                lambda _checked=False, scan_id=scan.scan_id: self.remove_requested.emit(scan_id)
            )
            row = _Row(_Elided(NAME_WIDTH), label(), _Elided(), remove)
            grid.addWidget(row.name, line, 0)
            grid.addWidget(row.links, line, 1, right)
            grid.addWidget(row.state, line, 2)
            grid.addWidget(remove, line, 3)
            grid.setRowMinimumHeight(line, 36)
            self._rows[scan.scan_id] = row
        grid.setRowStretch(len(scans) + 1, 1)
        self.area.setWidget(table)
