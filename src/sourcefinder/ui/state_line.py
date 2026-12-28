"""What the scan is doing right now, as a small moving sign and one line of text."""

from __future__ import annotations

from enum import Enum, auto
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QWidget

from sourcefinder.models import Issue, ScanProgress, ScanState
from sourcefinder.ui import theme
from sourcefinder.ui.widgets import Elided, set_tone


class Activity(Enum):
    """The states a user has to tell apart."""

    NONE = auto()
    BUSY = auto()
    WAITS = auto()
    #: Goes on only, or sooner, if the user does something.
    NEEDS_USER = auto()
    PAUSED = auto()
    DONE = auto()
    FAILED = auto()


_TONES = {
    Activity.BUSY: "",
    Activity.WAITS: "warn",
    Activity.NEEDS_USER: "warn",
    Activity.FAILED: "bad",
}


def activity(progress: ScanProgress | None) -> Activity:
    if progress is None:
        return Activity.NONE
    match progress.state:
        case ScanState.RUNNING:
            return Activity.BUSY
        case ScanState.WAITING:
            asks = progress.issue is Issue.BLOCKED
            return Activity.NEEDS_USER if asks else Activity.WAITS
        case ScanState.PAUSED:
            return Activity.PAUSED if progress.issue is None else Activity.NEEDS_USER
        case ScanState.COMPLETED:
            return Activity.DONE
        case ScanState.FAILED:
            return Activity.FAILED
        case _:
            return Activity.NONE


class _Sign(QWidget):
    SIZE, STEP_MS = 16, 60

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(self.SIZE, self.SIZE)
        self.activity = Activity.NONE
        self._angle = 0
        self._timer = QTimer(self, interval=self.STEP_MS)
        self._timer.timeout.connect(self._turn)

    def show_activity(self, value: Activity) -> None:
        if value is not self.activity:
            self.activity = value
            self.setVisible(value is not Activity.NONE)
            self._follow()
            self.update()

    def _follow(self) -> None:
        """Move only while there is something to see."""
        if self.activity is Activity.BUSY and self.isVisible():
            self._timer.start()
        else:
            self._timer.stop()

    def _turn(self) -> None:
        self._angle = (self._angle + 18) % 360
        self.update()

    def showEvent(self, _event: Any) -> None:
        self._follow()

    def hideEvent(self, _event: Any) -> None:
        self._follow()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ring = QRectF(2, 2, 12, 12)

        def pen(color: str, width: float = 2.0) -> None:
            painter.setPen(
                QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            )

        if self.activity is Activity.BUSY:
            pen(theme.LINE_STRONG)
            painter.drawEllipse(ring)
            pen(theme.TEXT)
            painter.drawArc(ring, -self._angle * 16, 100 * 16)
        elif self.activity is Activity.WAITS:
            pen(theme.WARN, 1.6)
            painter.drawEllipse(ring)
            painter.drawPolyline([QPointF(8, 4.8), QPointF(8, 8.2), QPointF(10.4, 9.6)])
        elif self.activity is Activity.NEEDS_USER:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.WARN))
            painter.drawEllipse(QRectF(1, 1, 14, 14))
            pen(theme.INVERSE)
            painter.drawLine(QPointF(8, 4.4), QPointF(8, 8.4))
            painter.drawPoint(QPointF(8, 11.4))
        elif self.activity is Activity.PAUSED:
            pen(theme.MUTED, 2.4)
            for x in (5.4, 10.6):
                painter.drawLine(QPointF(x, 4), QPointF(x, 12))
        elif self.activity is Activity.DONE:
            painter.drawPixmap(0, 0, theme.icon_pixmap("check", theme.TEXT))
        elif self.activity is Activity.FAILED:
            painter.drawPixmap(0, 0, theme.icon_pixmap("close", theme.BAD))


class StateLine(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.sign = _Sign()
        self.sign.setVisible(False)
        self.label = Elided("muted")
        line = QHBoxLayout(self)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        line.addWidget(self.sign)
        line.addWidget(self.label, 1)

    def show_state(self, value: Activity, text: str) -> None:
        self.sign.show_activity(value)
        self.label.show_text(text)
        set_tone(self.label, _TONES.get(value, "muted"))
