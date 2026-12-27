"""Runs the self-test: both search modes on the same products of one real shop."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from sourcefinder.ui.bridge import Bridge
from sourcefinder.ui.services import SelfTestReport
from sourcefinder.ui.text import parse_inputs
from sourcefinder.ui.widgets import button, label, resize_on_screen, set_tone

RunTest = Callable[[str, Callable[[str, float], None], threading.Event], SelfTestReport]


class SelfTestDialog(QDialog):
    """Modal, because the test and a scan would share the one browser window.

    While the test runs, closing only cancels it. The dialog goes away once the browser is closed.
    """

    _progressed = Signal(str, float)  # from the worker thread

    def __init__(self, bridge: Bridge, run: RunTest, shop: str, parent: QWidget | None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Self-Test")
        self.setModal(True)
        resize_on_screen(self, 760, 300)
        self._bridge, self._run = bridge, run
        self._cancel: threading.Event | None = None  # set while a test runs
        self._close_after = False
        self._archive: Path | None = None
        self._progressed.connect(self._show_progress)

        self.shop = QLineEdit(shop)
        self.shop.setPlaceholderText("eBay.de store link or seller name")
        self.shop.setAccessibleName("Store to test with")
        self.shop.returnPressed.connect(self.start)
        self.start_button = button("Start Test", self.start, "primary")
        self.start_button.setAutoDefault(False)
        entry = QHBoxLayout()
        entry.setSpacing(8)
        entry.addWidget(self.shop, 1)
        entry.addWidget(self.start_button)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.status = label("", "muted", wrap=True)
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.report.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.report.setAccessibleName("Report")
        self.file_note = label("", "muted", wrap=True)

        self.copy_button = button("Copy Report", self._copy)
        self.folder_button = button("Show File in Folder", self._show_folder)
        self.close_button = button("Close", self._press_close)
        for push in (self.copy_button, self.folder_button, self.close_button):
            push.setAutoDefault(False)
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addWidget(self.copy_button)
        foot.addWidget(self.folder_button)
        foot.addStretch(1)
        foot.addWidget(self.close_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)
        layout.addWidget(label("Which search works better for your stores?", size=16, bold=True))
        layout.addWidget(
            label(
                "The test searches the same 40 products of one store with Text First and with"
                " Image Search. It shows how many links each one finds, how long it takes and"
                " whether a website blocks it. It opens pages of eBay, Google and Amazon in the"
                " browser window, and is expected to take about 10 minutes.",
                "muted",
                wrap=True,
            )
        )
        layout.addLayout(entry)
        layout.addWidget(self.bar)
        layout.addWidget(self.status)
        layout.addWidget(self.report, 1)
        layout.addWidget(self.file_note)
        layout.addStretch(0)
        layout.addLayout(foot)
        self._show_state()

    @property
    def running(self) -> bool:
        return self._cancel is not None

    def start(self) -> None:
        if self.running:
            return
        shops, problem = parse_inputs(self.shop.text())
        if len(shops) > 1:
            problem = "Enter one store only."
        if problem:
            self._say(problem, "bad")
            return
        self._cancel = cancel = threading.Event()
        self._archive = None
        self.bar.setValue(0)
        self._say("Starting the browser")
        self._show_state()
        self._bridge.slow(
            lambda: self._run(shops[0], self._progressed.emit, cancel), self._done, self._failed
        )

    def cancel(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            self.close_button.setEnabled(False)
            self._say("Stopping the test and closing the browser")

    def _press_close(self) -> None:
        if self.running:
            self.cancel()  # and stay open, because the report covers what was tested so far
        else:
            self.reject()

    def reject(self) -> None:  # Escape and the window's own close button
        if self.running:
            self._close_after = True
            self.cancel()
        else:
            super().reject()

    def _show_progress(self, text: str, share: float) -> None:
        if self._cancel is not None and not self._cancel.is_set():
            self.bar.setValue(round(1000 * share))
            self._say(text)

    def _done(self, report: SelfTestReport) -> None:
        self._cancel = None
        self._archive = report.archive
        self.report.setPlainText(report.text)
        self.file_note.setText(
            f"Everything is also in the file “{report.archive.name}”. It holds copies of pages the"
            " test opened. These can name the region of your internet connection."
        )
        self._say("")
        self._show_state()
        if self._close_after:
            super().reject()

    def _failed(self, error: Exception) -> None:
        self._cancel = None
        self._say(str(error) or f"The test failed: {type(error).__name__}", "bad")
        self._show_state()
        if self._close_after:
            super().reject()

    def _say(self, text: str, tone: str = "muted") -> None:
        set_tone(self.status, tone)
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _show_state(self) -> None:
        finished = self._archive is not None
        self.shop.setEnabled(not self.running)
        self.start_button.setEnabled(not self.running)
        self.start_button.setText("Test Again" if finished else "Start Test")
        self.bar.setVisible(self.running)
        for widget in (self.report, self.file_note, self.copy_button, self.folder_button):
            widget.setVisible(finished)
        self.close_button.setEnabled(True)
        self.close_button.setText("Cancel Test" if self.running else "Close")
        if finished:
            resize_on_screen(self, max(self.width(), 760), max(self.height(), 680))

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.report.toPlainText())
        self._say("Report copied")

    def _show_folder(self) -> None:
        if self._archive is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._archive.parent)))
