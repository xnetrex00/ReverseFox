"""Virtual table model that holds only the pages near the visible rows."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    Qt,
    QTimer,
    Signal,
)

from sourcefinder.models import ResultQuery, ResultRow, ResultView
from sourcefinder.ui.bridge import Bridge
from sourcefinder.ui.text import status_label

PAGE = 200
MAX_PAGES = 24

EBAY_TITLE, AMAZON_TITLE, AMAZON_URL, CONFIDENCE, STATUS = range(5)
HEADERS = (
    "eBay product title",
    "Amazon product title",
    "Amazon URL",
    "Match confidence",
    "Match status",
)
ROW_ROLE = Qt.ItemDataRole.UserRole + 1

_Index = QModelIndex | QPersistentModelIndex
_ROOT = QModelIndex()


class ResultsModel(QAbstractTableModel):
    loaded = Signal()  # visible rows are up to date

    def __init__(self, bridge: Bridge, parent: Any = None) -> None:
        super().__init__(parent)
        self._bridge = bridge
        self._query = ResultQuery(scan_ids=())
        self._count = 0
        self._pages: OrderedDict[int, list[ResultRow]] = OrderedDict()
        self._stale: set[int] = set()
        self._visible = (0, 40)
        self._generation = 0
        self._loading = False
        self._timer = QTimer(self, singleShot=True, interval=15)
        self._timer.timeout.connect(self._load_visible)

    # Qt model interface

    def rowCount(self, parent: _Index = _ROOT) -> int:
        return 0 if parent.isValid() else self._count

    def columnCount(self, parent: _Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                failed = self._query.view is ResultView.ERROR
                return "Reason" if failed and section == AMAZON_TITLE else HEADERS[section]
            if role == Qt.ItemDataRole.TextAlignmentRole:
                side = (
                    Qt.AlignmentFlag.AlignRight
                    if section == CONFIDENCE
                    else Qt.AlignmentFlag.AlignLeft
                )
                return side | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, ROW_ROLE):
            return None
        row = self.row_at(index.row())
        if role == ROW_ROLE:
            return row
        if row is None:
            return "Loading" if role == Qt.ItemDataRole.DisplayRole else None
        column = index.column()
        if column == EBAY_TITLE:
            return row.ebay_title
        if column == AMAZON_TITLE:
            return row.amazon_title or row.error or ""
        if column == AMAZON_URL:
            return row.amazon_url or ""
        if role == Qt.ItemDataRole.ToolTipRole:
            return None
        if column == CONFIDENCE:
            return f"{row.confidence:.0f}%" if row.asin else ""
        return status_label(row)

    # Access for the window

    @property
    def current_query(self) -> ResultQuery:
        return self._query

    def row_at(self, row: int) -> ResultRow | None:
        page = self._pages.get(row // PAGE)
        offset = row % PAGE
        return page[offset] if page is not None and offset < len(page) else None

    def place_of(self, listing_id: str) -> int | None:
        """The row of a product, if it is on one of the pages in memory."""
        for page, rows in self._pages.items():
            for offset, row in enumerate(rows):
                if row.listing_id == listing_id:
                    return page * PAGE + offset
        return None

    def cached_rows(self) -> int:
        return sum(len(page) for page in self._pages.values())

    def set_visible_range(self, first: int, last: int) -> None:
        self._visible = (max(first, 0), max(last, first, 0))
        if self._missing():
            self._timer.start()

    # Loading. Only one page request is in flight, and it always serves what is visible *now*, so
    # dragging the scroll bar through 100,000 rows does not queue up work for rows already passed.

    def _wanted(self) -> list[int]:
        first, last = self._visible
        last_page = max(self._count - 1, 0) // PAGE
        return [page for page in range(first // PAGE, last // PAGE + 1) if page <= last_page]

    def _missing(self) -> list[int]:
        if not self._count:
            return []
        return [page for page in self._wanted() if page not in self._pages or page in self._stale]

    def _load_visible(self) -> None:
        pages = self._missing()
        if self._loading or not pages:
            return
        self._loading = True
        generation, query, fetch = self._generation, self._query, self._bridge.controller.results

        def work() -> dict[int, list[ResultRow]]:
            return {page: list(fetch(query, page * PAGE, PAGE)) for page in pages}

        def done(result: dict[int, list[ResultRow]]) -> None:
            self._loading = False
            # Queries run one after another, so this answer is newer than any applied snapshot.
            if generation == self._generation:
                self._store(result)
                self.loaded.emit()
            self._load_visible()

        def failed(error: Exception) -> None:
            self._loading = False
            self._bridge.failed.emit(error)

        self._bridge.query(work, done, failed)

    def _store(self, pages: dict[int, list[ResultRow]]) -> None:
        for page, rows in pages.items():
            unchanged = self._pages.get(page) == rows
            self._pages[page] = rows
            self._pages.move_to_end(page)
            self._stale.discard(page)
            if not unchanged and rows:
                first = page * PAGE
                last = min(first + len(rows), self._count) - 1
                if last >= first:
                    self.dataChanged.emit(self.index(first, 0), self.index(last, len(HEADERS) - 1))
        while len(self._pages) > MAX_PAGES:
            page, _ = self._pages.popitem(last=False)
            self._stale.discard(page)

    def reader(
        self, query: ResultQuery
    ) -> Callable[[], tuple[ResultQuery, int, dict[int, list[ResultRow]]]]:
        """Work for a query thread: the row count and the rows to show, read together."""
        same = query == self._query
        first, last = self._visible if same else (0, 0)
        controller = self._bridge.controller

        def work() -> tuple[ResultQuery, int, dict[int, list[ResultRow]]]:
            count = controller.result_count(query)
            last_page = max(count - 1, 0) // PAGE
            pages = (
                range(min(first // PAGE, last_page), min(last // PAGE, last_page) + 1)
                if count
                else ()
            )
            return (
                query,
                count,
                {page: list(controller.results(query, page * PAGE, PAGE)) for page in pages},
            )

        return work

    def apply(self, snapshot: tuple[ResultQuery, int, dict[int, list[ResultRow]]]) -> None:
        """Show what ``reader`` returned. The old rows stay until now, so nothing flickers."""
        query, count, pages = snapshot
        if query != self._query:
            self._generation += 1
            self.beginResetModel()
            self._query, self._count = query, count
            self._pages, self._stale = OrderedDict(sorted(pages.items())), set()
            self._visible = (0, 40)
            self.endResetModel()
        else:
            self._stale = set(self._pages)
            if count > self._count:
                self.beginInsertRows(QModelIndex(), self._count, count - 1)
                self._count = count
                self.endInsertRows()
            elif count < self._count:
                self.beginRemoveRows(QModelIndex(), count, self._count - 1)
                self._count = count
                self.endRemoveRows()
            self._store(pages)
        self.loaded.emit()
        if self._missing():
            self._timer.start()
