"""Keeps Python's garbage collection in the interface thread.

Python collects in whichever thread happens to allocate memory. If a thread of the engine finds a
window object that way, Qt takes it apart there while the interface thread may still deliver events
to it. That crashes the app.
"""

from __future__ import annotations

import gc

from PySide6.QtCore import QObject, QTimer


class GarbageCollector(QObject):
    """Turns the automatic collection off and does the same from a timer."""

    def __init__(self, parent: QObject | None = None, *, interval: int = 1000) -> None:
        super().__init__(parent)
        gc.disable()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._collect)
        self._timer.start(interval)

    @staticmethod
    def _collect() -> None:
        """The oldest generation that is due, which includes the younger ones."""
        counts = zip(gc.get_count(), gc.get_threshold(), strict=True)
        due = [generation for generation, (count, limit) in enumerate(counts) if count > limit]
        if due:
            gc.collect(due[-1])
