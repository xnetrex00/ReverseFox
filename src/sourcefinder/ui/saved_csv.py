"""Keeps the CSV that the app has saved by itself complete while the user reviews the results.

A queue saves its links when it ends. Whoever approves products after that expects them in the
file, also on the next day.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from sourcefinder.config import AppConfig
from sourcefinder.interfaces import ScanController
from sourcefinder.models import ExportFormat, ExportReport, QueueReport
from sourcefinder.ui.bridge import Bridge

#: So long after the last decision. Going through a list quickly then costs one file, not hundreds.
_DELAY_MS = 1500


@dataclass(frozen=True)
class SavedFile:
    path: str
    scan_ids: tuple[int, ...]

    def to_text(self) -> str:
        return json.dumps([self.path, *self.scan_ids])

    @staticmethod
    def from_text(text: str) -> SavedFile | None:
        try:
            path, *scan_ids = json.loads(text)
            return SavedFile(str(path), tuple(int(scan_id) for scan_id in scan_ids))
        except (ValueError, TypeError):
            return None


class SavedCsv(QObject):
    def __init__(
        self,
        bridge: Bridge,
        controller: ScanController,
        config: Callable[[], AppConfig],
        remembered: str,
        remember: Callable[[str], None],
        updated: Callable[[ExportReport], None],
        failed: Callable[[Path, Exception], None],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._bridge, self._controller, self._config = bridge, controller, config
        self._remember, self._updated, self._failed = remember, updated, failed
        self._file = SavedFile.from_text(remembered)
        self._timer = QTimer(self, singleShot=True, interval=_DELAY_MS)
        self._timer.timeout.connect(self._update)

    def follow(self, report: QueueReport | None) -> None:
        """Until a queue ends, the engine keeps its file up to date."""
        if report is None:
            return
        if report.finished_at is None:
            self._timer.stop()
        elif report.path is not None:
            file = SavedFile(report.path, report.scan_ids)
            if file != self._file:
                self._file = file
                self._remember(file.to_text())

    def decided(self, scan_ids: tuple[int, ...]) -> None:
        if self._file is not None and set(scan_ids) & set(self._file.scan_ids):
            self._timer.start()

    def _write(self, file: SavedFile) -> ExportReport | None:
        if not Path(file.path).exists():
            return None  # moved or deleted: that is the user's decision
        known = {scan.scan_id for scan in self._controller.scans()}
        scan_ids = [scan_id for scan_id in file.scan_ids if scan_id in known]
        if not scan_ids:
            return None
        config = self._config()
        try:
            return self._controller.export(
                file.path,
                ExportFormat.CSV,
                config.export_header,
                scan_ids,
                only_new=config.export_new_only,
            )
        except ValueError:
            return None  # every link was rejected, and there is no such thing as an empty export

    def _update(self) -> None:
        if (file := self._file) is None:
            return

        def done(report: ExportReport | None) -> None:
            if report is not None:
                self._updated(report)

        self._bridge.slow(
            lambda: self._write(file), done, lambda error: self._failed(Path(file.path), error)
        )

    def finish(self) -> None:
        """Do now what is still waiting, because the app closes."""
        if self._timer.isActive() and self._file is not None:
            self._timer.stop()
            self._write(self._file)
