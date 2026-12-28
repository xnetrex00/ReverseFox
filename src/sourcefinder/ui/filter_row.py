"""The filters above the table, and beside them what can be done with the shown list."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QEvent, QSize
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QSizePolicy, QWidget

from sourcefinder.ui.widgets import FilterTab

_GAP = 16


class FilterRow(QWidget):
    """Always fits. If it gets narrow, the actions move below, then only the chosen filter counts.

    Beside the open review panel a small window leaves about 500 pixels.
    """

    def __init__(self, tabs: Sequence[FilterTab], actions: Sequence[QWidget]) -> None:
        super().__init__()
        self._tabs, self._actions = tuple(tabs), tuple(actions)
        self._below = False
        self._filter_line, self._action_line = QHBoxLayout(), QHBoxLayout()
        self._filter_line.setSpacing(4)
        self._action_line.setSpacing(6)
        for tab in tabs:
            self._filter_line.addWidget(tab)
        self._filter_line.addStretch(1)
        self._action_line.addStretch(1)
        for action in actions:
            self._action_line.addWidget(action)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(_GAP)
        self._grid.setVerticalSpacing(8)
        self._grid.setColumnStretch(0, 1)
        self._grid.addLayout(self._filter_line, 0, 0)
        self._grid.addLayout(self._action_line, 0, 1)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    @property
    def wrapped(self) -> bool:
        return self._below

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def event(self, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize):
            self._arrange()
        return super().event(event)

    def _arrange(self) -> None:
        filters = sum(tab.full_width() for tab in self._tabs) + 4 * (len(self._tabs) - 1)
        shown = [a.sizeHint().width() for a in self._actions if not a.isHidden()]
        actions = sum(shown) + 6 * (len(shown) - 1) + _GAP if shown else 0
        for tab in self._tabs:
            tab.set_compact(filters > self.width())
        below = bool(shown) and filters + actions > self.width()
        if below != self._below:
            self._below = below
            self._grid.removeItem(self._action_line)
            place = (1, 0) if below else (0, 1)
            self._grid.addLayout(self._action_line, *place)
