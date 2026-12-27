"""Tells the user about the end of a queue, or about trouble, while they are elsewhere."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QWidget

from sourcefinder.ui import theme


class Notifier(QObject):
    """A Windows notification and a flashing taskbar button.

    Silent while the app is in front: the window says the same. The icon next to the clock, which
    Windows needs for a notification, disappears as soon as the user is back.
    """

    def __init__(self, window: QWidget, is_in_front: Callable[[], bool] | None = None) -> None:
        super().__init__(window)
        self._window = window
        self._is_in_front = is_in_front or _app_is_active
        self._tray: QSystemTrayIcon | None = None
        app = QApplication.instance()
        assert isinstance(app, QApplication)
        app.applicationStateChanged.connect(self._state_changed)

    def tell(self, title: str, text: str) -> None:
        if self._is_in_front():
            return
        QApplication.alert(self._window)
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        if self._tray is None:
            self._tray = QSystemTrayIcon(theme.app_icon(), self)
            self._tray.setToolTip("SourceFinder")
            self._tray.messageClicked.connect(self._show_window)
            self._tray.activated.connect(lambda _reason: self._show_window())
        self._tray.show()
        self._tray.showMessage(title, text, theme.app_icon())

    def _show_window(self) -> None:
        self._window.setWindowState(self._window.windowState() & ~Qt.WindowState.WindowMinimized)
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()

    def _state_changed(self, state: Qt.ApplicationState) -> None:
        if state is Qt.ApplicationState.ApplicationActive and self._tray is not None:
            self._tray.hide()


def _app_is_active() -> bool:
    return QGuiApplication.applicationState() is Qt.ApplicationState.ApplicationActive
