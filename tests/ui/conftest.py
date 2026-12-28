"""UI tests run without a screen and against the invented controller."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent))

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from ui_harness import Harness

from sourcefinder.ui import theme
from sourcefinder.ui.garbage import GarbageCollector


@pytest.fixture(scope="session")
def app() -> QApplication:
    application = QApplication.instance() or QApplication([])
    assert isinstance(application, QApplication)
    theme.apply_theme(application)
    GarbageCollector(application, interval=100)
    return application


@pytest.fixture
def harness(app: QApplication, tmp_path: Path) -> Iterator[Harness]:
    result = Harness(tmp_path)
    yield result
    for window in result.opened:
        window.close()
        window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
