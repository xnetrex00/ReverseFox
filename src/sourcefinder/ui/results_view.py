"""Results table: fixed row height, painted by one delegate."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QPersistentModelIndex,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QFontMetrics,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QWidget,
)

from sourcefinder.models import Decision, MatchStatus, ResultRow
from sourcefinder.ui import theme
from sourcefinder.ui.results_model import (
    AMAZON_TITLE,
    AMAZON_URL,
    CONFIDENCE,
    EBAY_TITLE,
    ROW_ROLE,
    STATUS,
    ResultsModel,
)
from sourcefinder.ui.text import status_label

ROW_HEIGHT = 38
STATUS_COLORS = {
    MatchStatus.EXACT: theme.GOOD,
    MatchStatus.REVIEW: theme.WARN,
    MatchStatus.NOT_FOUND: theme.NONE,
    MatchStatus.ERROR: theme.BAD,
}
_Index = QModelIndex | QPersistentModelIndex


def row_color(row: ResultRow) -> str:
    if row.decision is Decision.APPROVED:
        return theme.GOOD
    if row.decision is Decision.REJECTED:
        return theme.NONE
    return STATUS_COLORS[row.status]


def short_url(url: str) -> str:
    return url.removeprefix("https://www.")


class ResultsDelegate(QStyledItemDelegate):
    def sizeHint(self, _option: QStyleOptionViewItem, _index: _Index) -> QSize:
        return QSize(80, ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: _Index) -> None:
        rect: QRect = option.rect  # type: ignore[attr-defined]
        state = option.state  # type: ignore[attr-defined]
        painter.save()
        if state & QStyle.StateFlag.State_Selected:
            painter.fillRect(rect, QColor(theme.SELECTION))
        elif state & QStyle.StateFlag.State_MouseOver:
            painter.fillRect(rect, QColor(theme.SURFACE))
        painter.setPen(QPen(QColor(theme.LINE), 1))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())

        row: ResultRow | None = index.data(ROW_ROLE)
        content = rect.adjusted(10, 0, -10, 0)
        if row is None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.RAISED))
            width = min(content.width(), 60 + (index.row() * 37 + index.column() * 53) % 120)
            painter.drawRoundedRect(QRectF(content.x(), content.center().y() - 4, width, 8), 4, 4)
        else:
            painter.setFont(option.font)  # type: ignore[attr-defined]
            self._paint_cell(painter, content, index.column(), row, option.fontMetrics)  # type: ignore[attr-defined]
        painter.restore()

    def _paint_cell(
        self, painter: QPainter, rect: QRect, column: int, row: ResultRow, metrics: QFontMetrics
    ) -> None:
        align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        color = theme.TEXT
        if column == EBAY_TITLE:
            text = row.ebay_title
        elif column == AMAZON_TITLE:
            text, color = (row.amazon_title, theme.TEXT) if row.amazon_title else ("–", theme.FAINT)
        elif column == AMAZON_URL:
            text, color = row.amazon_url or "–", theme.MUTED if row.amazon_url else theme.FAINT
            if metrics.horizontalAdvance(text) > rect.width():
                text = short_url(text)
        elif column == CONFIDENCE:
            text, color = (f"{row.confidence:.0f}%", theme.TEXT) if row.asin else ("–", theme.FAINT)
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight
        else:
            text = status_label(row)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(row_color(row)))
            painter.drawEllipse(QPointF(rect.x() + 4, rect.center().y() + 0.5), 4, 4)
            rect = rect.adjusted(16, 0, 0, 0)
        painter.setPen(QColor(color))
        painter.drawText(
            rect, align, metrics.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        )


class ResultsView(QTableView):
    inspect_requested = Signal()

    def __init__(self, model: ResultsModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._results = model
        self.setModel(model)
        self.setItemDelegate(ResultsDelegate(self))
        self.setAccessibleName("Results")
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setMouseTracking(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTabKeyNavigation(False)
        rows = self.verticalHeader()
        rows.setVisible(False)
        rows.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        rows.setMinimumSectionSize(ROW_HEIGHT)
        rows.setDefaultSectionSize(ROW_HEIGHT)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setFixedHeight(34)
        header.setHighlightSections(False)
        header.setSectionsClickable(False)
        self.verticalScrollBar().valueChanged.connect(self._report_range)
        model.rowsInserted.connect(self._report_range)
        model.modelReset.connect(self._report_range)
        self.doubleClicked.connect(lambda _index: self.inspect_requested.emit())

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        width = self.viewport().width()
        status, confidence = 142, 132
        url = 262 if width >= 1060 else 206 if width >= 900 else 0
        self.setColumnHidden(AMAZON_URL, url == 0)  # beside the review panel the titles matter more
        titles = max(width - status - confidence - url, 200)
        self.setColumnWidth(EBAY_TITLE, titles - titles // 2)
        self.setColumnWidth(AMAZON_TITLE, titles // 2)
        self.setColumnWidth(AMAZON_URL, url)
        self.setColumnWidth(CONFIDENCE, confidence)
        self.setColumnWidth(STATUS, status)
        self._report_range()

    def _report_range(self, *_args: Any) -> None:
        first = max(self.rowAt(0), 0)
        self._results.set_visible_range(first, first + self.viewport().height() // ROW_HEIGHT + 2)

    def current_row(self) -> ResultRow | None:
        index = self.currentIndex()
        return self._results.row_at(index.row()) if index.isValid() else None

    def keyPressEvent(self, event: Any) -> None:
        row = self.current_row()
        if event.matches(QKeySequence.StandardKey.Copy) and row and row.amazon_url:
            QGuiApplication.clipboard().setText(row.amazon_url)
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.inspect_requested.emit()
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event: Any) -> None:
        if event.reason() == event.Reason.Mouse:
            index = self.indexAt(event.pos())
            position = event.globalPos()
        else:
            index = self.currentIndex()
            position = self.viewport().mapToGlobal(self.visualRect(index).bottomLeft())
        row = self._results.row_at(index.row()) if index.isValid() else None
        if row is None:
            return
        menu = QMenu(self)
        copy = QAction("Copy Amazon link", menu)
        copy.triggered.connect(lambda: QGuiApplication.clipboard().setText(row.amazon_url or ""))
        amazon = QAction("Open on Amazon", menu)
        amazon.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(row.amazon_url or "")))
        ebay = QAction("Open on eBay", menu)
        ebay.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(row.ebay_url)))
        for action in (copy, amazon):
            action.setEnabled(bool(row.amazon_url))
        ebay.setEnabled(row.ebay_url.startswith("https://"))
        menu.addActions([copy, amazon, ebay])
        menu.exec(position)

    def viewportEvent(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ToolTip:  # only when the text does not fit
            index = self.indexAt(event.pos())  # type: ignore[attr-defined]
            text = index.data(Qt.ItemDataRole.ToolTipRole) if index.isValid() else None
            if (
                not text
                or self.fontMetrics().horizontalAdvance(text)
                <= self.columnWidth(index.column()) - 20
            ):
                return True
        return super().viewportEvent(event)
