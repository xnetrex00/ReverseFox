"""Shows which parts of a store were not read in full."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from sourcefinder.models import Partition, PartitionStatus
from sourcefinder.ui.text import number, plural
from sourcefinder.ui.widgets import button, label, resize_on_screen

STATUS_TEXT = {
    PartitionStatus.PENDING: ("Not read yet", "muted"),
    PartitionStatus.TRUNCATED: ("Incomplete", "warn"),
    PartitionStatus.FAILED: ("Failed", "bad"),
}
SHOWN = 200


class CoverageDialog(QDialog):
    def __init__(
        self, parts: Sequence[tuple[str, Partition]], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Incomplete Store Scan")
        resize_on_screen(self, 660, 440)
        relevant = [(store, p) for store, p in parts if p.status is not PartitionStatus.SPLIT]
        open_parts = [(store, p) for store, p in relevant if p.status in STATUS_TEXT]
        missing = sum(max((p.expected or 0) - p.retrieved, 0) for _, p in open_parts)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)
        done = len(relevant) - len(open_parts)
        layout.addWidget(
            label(
                f"{done} of {plural(len(relevant), 'part')} of the store read in full",
                size=16,
                bold=True,
            )
        )
        if missing:
            text = f"About {plural(missing, 'product')} are missing from this scan."
            layout.addWidget(label(text, "muted", wrap=True))

        table = QWidget()
        grid = QGridLayout(table)
        grid.setContentsMargins(0, 0, 14, 0)
        grid.setHorizontalSpacing(20)
        grid.setVerticalSpacing(9)
        grid.setColumnStretch(0, 1)
        right = Qt.AlignmentFlag.AlignRight
        grid.addWidget(label("Part of the store", "faint", 12), 0, 0)
        grid.addWidget(label("Read", "faint", 12), 0, 1, right)
        grid.addWidget(label("On eBay", "faint", 12), 0, 2, right)
        grid.addWidget(label("Status", "faint", 12), 0, 3)
        stores = len({store for store, _ in relevant}) > 1
        for line, (store, part) in enumerate(open_parts[:SHOWN], start=1):
            state, tone = STATUS_TEXT[part.status]
            grid.addWidget(
                label(f"{store}: {part.key}" if stores else part.key, wrap=True), line, 0
            )
            grid.addWidget(label(number(part.retrieved)), line, 1, right)
            grid.addWidget(
                label("–" if part.expected is None else number(part.expected)), line, 2, right
            )
            grid.addWidget(label(state, tone), line, 3)
        grid.setRowStretch(min(len(open_parts), SHOWN) + 1, 1)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(table)
        layout.addWidget(area, 1)
        if len(open_parts) > SHOWN:
            layout.addWidget(
                label(f"{number(len(open_parts) - SHOWN)} more parts are not listed.", "muted")
            )
        foot = QHBoxLayout()
        foot.addStretch(1)
        foot.addWidget(button("Close", self.accept))
        layout.addLayout(foot)
