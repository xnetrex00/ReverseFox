"""Helpers shared by the UI tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fake_controller import FakeController, fake_services
from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest

from sourcefinder.config import AppConfig
from sourcefinder.ui.main_window import MainWindow


class Harness:
    """Opens windows on fake controllers and closes them again."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.opened: list[MainWindow] = []
        self.saved_configs: list[AppConfig] = []

    def open(self, controller: FakeController, config: AppConfig | None = None) -> MainWindow:
        settings = QSettings(str(self.folder / "window.ini"), QSettings.Format.IniFormat)
        window = MainWindow(
            controller,
            config or AppConfig(),
            fake_services(),
            settings=settings,
            store_config=self.saved_configs.append,
        )
        window._confirm_close = lambda: True  # type: ignore[method-assign]
        self.opened.append(window)
        window.show()
        self.settle(window)
        return window

    @staticmethod
    def settle(window: MainWindow, timeout: int = 5000) -> None:
        """Wait until the window shows the controller's current state."""
        window.refresh()
        waited = 0
        while (window._reading or window._dirty) and waited < timeout:
            QTest.qWait(5)
            waited += 5
        QTest.qWait(30)


def wait_until(condition: Callable[[], object], timeout: int = 5000) -> None:
    waited = 0
    while not condition():
        assert waited < timeout, "timed out"
        QTest.qWait(10)
        waited += 10
