"""Bottom bar: what just happened on the left, copy and export on the right."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QHBoxLayout, QMenu, QToolButton, QWidget

from sourcefinder.models import ExportFormat
from sourcefinder.ui import theme
from sourcefinder.ui.text import plural
from sourcefinder.ui.widgets import button, label, set_tone

MESSAGE_MS = 12_000


class ExportBar(QWidget):
    copy_requested = Signal()
    #: ExportFormat, and whether to include links that were exported before
    export_requested = Signal(object, bool)
    header_toggled = Signal(bool)
    message_ended = Signal()

    def __init__(self, header: bool) -> None:
        super().__init__()
        self._links = self._new = self._review = 0
        self._header = header
        self._action: Callable[[], None] | None = None
        self._timer = QTimer(self, singleShot=True, interval=MESSAGE_MS)
        self._timer.timeout.connect(self._end_message)

        self.message = label("", "muted")
        self.action = button("", self._run_action, "link")
        self.action.setVisible(False)
        self.copy = button("Copy All Amazon Links", self.copy_requested.emit)
        self.export = button(
            "Export CSV", lambda: self.export_requested.emit(ExportFormat.CSV, False), "primary"
        )
        self.export.setProperty("split", "left")
        self.more = QToolButton()
        self.more.setProperty("kind", "primary")
        self.more.setProperty("split", "right")
        self.more.setToolTip("Other export formats")
        self.more.setAccessibleName("Other export formats")
        self.more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more.setMenu(self._menu())
        for widget in (self.copy, self.export, self.more):
            widget.setFixedHeight(38)

        split = QHBoxLayout()
        split.setSpacing(1)
        split.addWidget(self.export)
        split.addWidget(self.more)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(24, 12, 24, 14)
        layout.setSpacing(8)
        layout.addWidget(self.message)
        layout.addWidget(self.action)
        layout.addStretch(1)
        layout.addWidget(self.copy)
        layout.addLayout(split)
        self.set_header(header)
        self.set_amounts(0, 0, 0)

    def _menu(self) -> QMenu:
        menu = QMenu(self)
        self.all_action = QAction("Export All Links as CSV…", menu)
        self.all_action.triggered.connect(
            lambda: self.export_requested.emit(ExportFormat.CSV, True)
        )
        self.txt_action = QAction("Export as TXT…", menu)
        self.txt_action.triggered.connect(
            lambda: self.export_requested.emit(ExportFormat.TXT, False)
        )
        self.asin_action = QAction("Export ASINs Only…", menu)
        self.asin_action.triggered.connect(
            lambda: self.export_requested.emit(ExportFormat.ASIN, False)
        )
        self.header_action = QAction("", menu)
        self.header_action.triggered.connect(lambda: self.header_toggled.emit(not self._header))
        menu.addActions([self.all_action, self.txt_action, self.asin_action])
        menu.addSeparator()
        menu.addAction(self.header_action)
        return menu

    @property
    def links(self) -> int:
        return self._links

    @property
    def new_links(self) -> int:
        return self._new

    def set_header(self, header: bool) -> None:
        changed, self._header = header != self._header, header
        self.header_action.setText(
            "Remove Header Row from CSV" if header else "Add Header Row to CSV"
        )
        if changed:
            now = "now start with the header amazon_url" if header else "now have no header"
            self.say(f"CSV files {now}")

    def set_amounts(self, links: int, new: int, review: int) -> None:
        """``new`` is how many of the links an export contains unless it asks for all."""
        self._links, self._new, self._review = links, new, review
        for widget in (self.copy, self.more):
            widget.setEnabled(links > 0)
        self.export.setEnabled(new > 0)
        for action in (self.txt_action, self.asin_action):
            action.setEnabled(new > 0)
        self.all_action.setVisible(new < links)
        self.more.setIcon(theme.icon("chevron", theme.INVERSE if links else theme.DISABLED))
        if not self._timer.isActive():
            self._show_amounts()

    def say(
        self, text: str, action: tuple[str, Callable[[], None]] | None = None, tone: str = ""
    ) -> None:
        self.message.setText(text)
        set_tone(self.message, tone)
        self._action = action[1] if action else None
        self.action.setText(action[0] if action else "")
        self.action.setVisible(action is not None)
        self._timer.start()

    def _run_action(self) -> None:
        if self._action is not None:
            self._action()

    def _end_message(self) -> None:
        self._action = None
        self.message_ended.emit()
        self._show_amounts()

    def _show_amounts(self) -> None:
        self.action.setVisible(False)
        text = ""
        if self._links:
            text = f"{plural(self._links, 'unique link')} ready to export"
            if self._new < self._links:
                text = f"{plural(self._new, 'new link')} ready to export"
            if not self._new:
                text = "No new links since the last export"
            if self._review:
                text += f", {plural(self._review, 'product')} left to review"
        self.message.setText(text)
        set_tone(self.message, "muted")
