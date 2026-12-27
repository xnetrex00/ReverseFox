"""The window must fit on the free part of the screen, or the taskbar hides the export buttons."""

from __future__ import annotations

import pytest
from fake_controller import FakeController
from PySide6.QtCore import QRect, QSize
from PySide6.QtWidgets import QApplication
from ui_harness import Harness, pause

from sourcefinder.ui.main_window import MainWindow
from sourcefinder.ui.widgets import TITLE_BAR, fitted

LAPTOP = QRect(0, 0, 1280, 672)  # 1920 x 1080 at 150 %, without the taskbar


@pytest.mark.parametrize(
    ("free", "wanted", "expected"),
    [
        (QRect(0, 0, 1920, 1032), QRect(320, 106, 1280, 820), QRect(320, 106, 1280, 820)),
        (LAPTOP, QRect(0, -74, 1280, 820), QRect(0, 34, 1280, 638)),
        (QRect(0, 0, 1024, 720), QRect(-128, -50, 1280, 820), QRect(0, 34, 1024, 686)),
        # second screen on the left, taskbar at the top
        (QRect(-1920, 48, 1920, 1032), QRect(-200, 900, 1280, 820), QRect(-1280, 260, 1280, 820)),
    ],
)
def test_fitted(free: QRect, wanted: QRect, expected: QRect) -> None:
    assert TITLE_BAR == 34
    assert fitted(wanted, free) == expected
    assert free.contains(expected.adjusted(0, -TITLE_BAR, 0, 0))


def test_smallest_size_fits_on_a_laptop() -> None:
    window = MainWindow.MINIMUM
    assert fitted(QRect(0, 0, 1280, 820), LAPTOP).size().expandedTo(window) == QSize(1280, 638)


def test_saved_size_of_a_larger_screen_is_reduced(app: QApplication, harness: Harness) -> None:
    first = harness.open(FakeController())
    free = first.screen().availableGeometry()
    first.setGeometry(100, 100, free.width() + 600, free.height() + 600)
    pause(20)
    first.close()
    second = harness.open(FakeController())
    assert second.height() <= free.height() - TITLE_BAR
    assert second.geometry().bottom() <= free.bottom()
