"""Small widgets that style sheets alone cannot draw."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeyEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionComboBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sourcefinder.ui import theme


def button(text: str, on_click: Callable[[], None], kind: str = "") -> QPushButton:
    result = QPushButton(text)
    if kind:
        result.setProperty("kind", kind)
    result.setAutoDefault(False)
    result.clicked.connect(lambda _checked=False: on_click())
    return result


def icon_button(icon: str, name: str) -> QToolButton:
    result = QToolButton()
    result.setProperty("kind", "icon")
    result.setIcon(theme.icon(icon))
    result.setToolTip(name)
    result.setAccessibleName(name)
    return result


def label(
    text: str = "", tone: str = "", size: int = 0, *, bold: bool = False, wrap: bool = False
) -> QLabel:
    result = QLabel(text)
    result.setTextFormat(
        Qt.TextFormat.PlainText
    )  # titles come from eBay and Amazon: never render markup
    if tone:
        result.setProperty("tone", tone)
    if size or bold:
        result.setFont(
            theme.font(size or 13, QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        )
    result.setWordWrap(wrap)
    return result


def set_tone(widget: QWidget, tone: str) -> None:
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone)
        theme.refresh_style(widget)


class Elided(QLabel):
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


#: Room for the title bar, whose real height is unknown before the window is shown.
TITLE_BAR = 34


def fitted(wanted: QRect, free: QRect) -> QRect:
    """Shrink and move the inside of a window so that all of it fits on the free screen area."""
    area = free.adjusted(0, TITLE_BAR, 0, 0)
    size = wanted.size().boundedTo(area.size())
    left = max(area.left(), min(wanted.left(), area.left() + area.width() - size.width()))
    top = max(area.top(), min(wanted.top(), area.top() + area.height() - size.height()))
    return QRect(left, top, size.width(), size.height())


def resize_on_screen(window: QWidget, width: int, height: int) -> None:
    """Like ``resize``, but no larger than the screen without its taskbar."""
    free = window.screen().availableGeometry()
    if window.isVisible():
        window.setGeometry(fitted(QRect(window.geometry().topLeft(), QSize(width, height)), free))
    else:  # Qt centers a new dialog on its parent
        window.resize(fitted(QRect(0, 0, width, height), free).size())


def hairline() -> QFrame:
    line = QFrame()
    line.setProperty("role", "hairline")
    line.setFixedHeight(1)
    return line


class StoreInput(QPlainTextEdit):
    """Takes one store, or grows to several lines when more are pasted. Enter starts the scan."""

    submitted = Signal()
    MAX_LINES = 5

    def __init__(self) -> None:
        super().__init__()
        self.setPlaceholderText("Paste one or more eBay.de store links or seller names")
        self.setAccessibleName("eBay Store URL")
        self.setTabChangesFocus(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0)
        self.setFont(theme.font(14))
        self.textChanged.connect(self._fit)
        self._fit()

    def _fit(self) -> None:
        line = QFontMetrics(self.font()).lineSpacing()
        lines = min(max(self.blockCount(), 1), self.MAX_LINES)
        margin = (42 - line) // 2
        self.setViewportMargins(4, margin - 1, 0, 0)
        self.setFixedHeight(42 + (lines - 1) * line)
        scroll = self.blockCount() > self.MAX_LINES
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if scroll
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            self.submitted.emit()
            return
        super().keyPressEvent(event)

    def set_invalid(self, invalid: bool) -> None:
        if bool(self.property("invalid")) != invalid:
            self.setProperty("invalid", invalid)
            theme.refresh_style(self)


class OutcomeBar(QProgressBar):
    """Progress bar whose filled part shows what the scanned products turned into."""

    def __init__(self) -> None:
        super().__init__()
        self.setRange(0, 1000)
        self.setTextVisible(False)
        self.setFixedHeight(10)
        self.setAccessibleName("Scan progress")
        self._segments: list[tuple[int, str]] = []
        self._total = 0

    def set_counts(self, total: int, links: int, review: int, not_found: int, errors: int) -> None:
        segments = [
            (links, theme.GOOD),
            (review, theme.WARN),
            (not_found, theme.NONE),
            (errors, theme.BAD),
        ]
        if total == self._total and segments == self._segments:
            return
        self._total, self._segments = total, segments
        done = sum(count for count, _ in segments)
        self.setValue(min(1000 * done // total, 1000) if total else 0)
        self.setToolTip(
            f"{links:,} matched, {review:,} to review, {not_found:,} not found, {errors:,} errors"
            if done
            else ""
        )
        self.update()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(area, area.height() / 2, area.height() / 2)
        painter.setClipPath(clip)
        painter.fillRect(area, QColor(theme.RAISED))
        if not self._total:
            return
        x = 0.0
        scale = area.width() / max(self._total, sum(count for count, _ in self._segments))
        for count, color in self._segments:
            if count:
                width = max(count * scale, 2.0)  # a single error in 100,000 products stays visible
                painter.fillRect(QRectF(x, 0, width, area.height()), QColor(color))
                x += width
                painter.fillRect(QRectF(x - 1, 0, 1, area.height()), QColor(theme.BG))


class Choice(QWidget):
    """Two or three options side by side, exactly one of them chosen."""

    changed = Signal(object)

    def __init__(self, name: str, options: Sequence[tuple[Any, str, str]], chosen: Any) -> None:
        super().__init__()
        self.setObjectName("choice")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAccessibleName(name)
        self.setFixedHeight(42)
        self._group = QButtonGroup(self)
        self._values: list[Any] = []
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(2)
        for value, title, note in options:
            option = QPushButton(title)
            option.setProperty("kind", "option")
            option.setCheckable(True)
            option.setToolTip(note)
            option.setAccessibleDescription(note)
            option.setChecked(value == chosen)
            self._group.addButton(option, len(self._values))
            self._values.append(value)
            layout.addWidget(option)
        self._group.idClicked.connect(lambda place: self.changed.emit(self._values[place]))

    def value(self) -> Any:
        return self._values[self._group.checkedId()]


class Figure(QWidget):
    """One number with its name."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self._value = label("0", size=24)
        self._value.setFont(theme.font(24, QFont.Weight.Medium))
        self._name = label(name, "muted", 12)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self._value)
        layout.addWidget(self._name)
        self.setAccessibleName(name)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set(self, value: str) -> None:
        if value != self._value.text():
            self._value.setText(value)
            self.setAccessibleDescription(value)

    def value(self) -> str:
        return self._value.text()

    def name_width(self) -> int:
        return self._name.sizeHint().width()


class FigureRow(QWidget):
    """Numbers side by side. Without room for their names, beside an open panel, they step aside."""

    def __init__(self, figures: Sequence[Figure]) -> None:
        super().__init__()
        self._figures = tuple(figures)
        self._inner = QWidget()
        line = QHBoxLayout(self._inner)
        line.setContentsMargins(0, 16, 0, 0)
        line.setSpacing(16)
        for figure in figures:
            line.addWidget(figure, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._inner)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, _event: Any) -> None:
        needed = sum(figure.name_width() for figure in self._figures)
        self._inner.setVisible(self.width() >= needed + 16 * (len(self._figures) - 1))


class FilterTab(QAbstractButton):
    """Filter with a colored mark, a name and a live count. Doubles as the legend of the bar."""

    def __init__(self, name: str, color: str | None) -> None:
        super().__init__()
        self.setText(name)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._color = color
        self._count = 0
        self._compact = False
        self.setFont(theme.font(13, QFont.Weight.Medium))
        self.toggled.connect(lambda _on: self.updateGeometry())

    def set_count(self, count: int) -> None:
        if count != self._count:
            self._count = count
            self.setAccessibleName(f"{self.text()}, {count}")
            self.updateGeometry()
            self.update()

    def set_compact(self, compact: bool) -> None:
        """Without its count, unless it is the chosen one."""
        if compact != self._compact:
            self._compact = compact
            self.updateGeometry()
            self.update()

    def _counts(self) -> bool:
        return self.isChecked() or not self._compact

    def full_width(self) -> int:
        metrics = self.fontMetrics()
        words = metrics.horizontalAdvance(self.text()) + (14 if self._color else 0)
        return words + metrics.horizontalAdvance(f"{self._count:,}") + 28

    def sizeHint(self) -> QSize:
        count = self.fontMetrics().horizontalAdvance(f"{self._count:,}") + 6
        return QSize(self.full_width() - (0 if self._counts() else count), 32)

    minimumSizeHint = sizeHint

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self.isChecked() or self.underMouse():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.RAISED if self.isChecked() else theme.SURFACE))
            painter.drawRoundedRect(area, 7, 7)
        if self.hasFocus():
            painter.setPen(QColor(theme.FOCUS))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(area, 7, 7)
        x = 11.0
        if self._color:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(self._color))
            painter.drawEllipse(QPointF(x + 4, area.center().y()), 4, 4)
            x += 14
        metrics = self.fontMetrics()
        middle = Qt.AlignmentFlag.AlignVCenter
        painter.setFont(self.font())
        painter.setPen(QColor(theme.TEXT if self.isChecked() else theme.MUTED))
        painter.drawText(area.adjusted(x, 0, 0, 0), middle, self.text())
        if not self._counts():
            return
        x += metrics.horizontalAdvance(self.text()) + 6
        painter.setPen(QColor(theme.MUTED if self.isChecked() else theme.FAINT))
        painter.drawText(area.adjusted(x, 0, 0, 0), middle, f"{self._count:,}")


class ComboBox(QComboBox):
    """Flat selector with a chevron. ``heading`` makes it read as the title of what follows."""

    def __init__(self, *, heading: bool = False) -> None:
        super().__init__()
        self._heading = heading
        self.setFont(theme.font(16, QFont.Weight.DemiBold) if heading else theme.font(13))
        self.setMinimumHeight(34)
        self.setMaxVisibleItems(16)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.view().setStyleSheet(
            f"QAbstractItemView {{ background: {theme.RAISED}; outline: none; padding: 4px;"
            f" border: 1px solid {theme.LINE_STRONG}; }}"
            f"QAbstractItemView::item {{ min-height: 30px; padding: 0 8px; }}"
            f"QAbstractItemView::item:selected {{ background: #3A4047; }}"
        )

    def sizeHint(self) -> QSize:
        width = self.fontMetrics().horizontalAdvance(self.currentText()) + (
            30 if self._heading else 44
        )
        return QSize(min(width, 420), 34)

    def minimumSizeHint(self) -> QSize:
        # a long store name gives way before the buttons beside it do
        return QSize(min(self.sizeHint().width(), 110 if self._heading else 420), 34)

    def wheelEvent(self, event: Any) -> None:
        event.ignore()  # scrolling past must not change a setting or the selected store

    def paintEvent(self, _event: Any) -> None:
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)  # type: ignore[attr-defined]
        if not self._heading:
            painter.setPen(QColor(theme.FOCUS if focused else theme.LINE_STRONG))
            painter.setBrush(QColor(theme.SURFACE))
            painter.drawRoundedRect(area, 7, 7)
        elif focused:
            painter.setPen(QColor(theme.FOCUS))
            painter.drawRoundedRect(area, 7, 7)
        left = 2 if self._heading else 10
        text_area = area.adjusted(left, 0, -24, 0)
        faded = not self.isEnabled() and not self._heading
        painter.setPen(QColor(theme.DISABLED if faded else theme.TEXT))
        painter.setFont(self.font())
        text = self.fontMetrics().elidedText(
            self.currentText(), Qt.TextElideMode.ElideRight, int(text_area.width())
        )
        painter.drawText(text_area, Qt.AlignmentFlag.AlignVCenter, text)
        used = left + self.fontMetrics().horizontalAdvance(text)
        x = min(used + 6, area.width() - 20) if self._heading else area.width() - 24
        if self.isEnabled():
            chevron = theme.icon_pixmap("chevron", theme.MUTED)
            painter.drawPixmap(QPointF(x, area.center().y() - 8), chevron)


class CheckBox(QCheckBox):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setMinimumHeight(26)

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 30, 26)

    def hitButton(self, position: Any) -> bool:
        return bool(self.rect().contains(position))

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(1.5, self.height() / 2 - 8.5, 17, 17)
        on = self.isChecked()
        edge = theme.FOCUS if self.hasFocus() else theme.TEXT if on else "#6B737B"
        painter.setPen(QPen(QColor(edge if self.isEnabled() else theme.DISABLED), 1.2))
        fill = theme.TEXT if on and self.isEnabled() else theme.DISABLED if on else theme.SURFACE
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(box, 4.5, 4.5)
        if on:
            painter.drawPixmap(
                QPointF(box.x() + 1, box.y() + 0.5), theme.icon_pixmap("check", theme.INVERSE)
            )
        painter.setPen(QColor(theme.TEXT if self.isEnabled() else theme.DISABLED))
        painter.drawText(
            self.rect().adjusted(28, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, self.text()
        )


class WithPanel(QWidget):
    """A page and a panel on its right, which takes a share of the width while it is shown."""

    SHARE, LEAST, MOST = 0.34, 360, 520

    def __init__(self, page: QWidget, panel: QWidget) -> None:
        super().__init__()
        self._panel = panel
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(page, 1)
        layout.addWidget(panel)

    def resizeEvent(self, _event: Any) -> None:
        share = int(self.width() * self.SHARE)
        self._panel.setFixedWidth(min(max(share, self.LEAST), self.MOST))
