from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from fake_controller import FakeController, fake_services
from PySide6.QtGui import QGuiApplication
from ui_harness import Harness, wait_until

from sourcefinder.config import AppConfig
from sourcefinder.models import ScanState
from sourcefinder.providers import selftest
from sourcefinder.ui.main_window import MainWindow
from sourcefinder.ui.self_test_dialog import SelfTestDialog


def open_dialog(window: MainWindow, shop: str) -> SelfTestDialog:
    window.open_self_test()
    dialog = window._self_test
    assert dialog is not None
    dialog.shop.setText(shop)
    return dialog


def test_report_is_shown_and_copied(harness: Harness) -> None:
    dialog = open_dialog(harness.open(FakeController()), "shop_a")
    assert not dialog.report.isVisible()
    dialog.start_button.click()
    assert dialog.running
    assert not dialog.start_button.isEnabled()
    wait_until(lambda: not dialog.running)
    assert dialog.report.toPlainText() == "Invented report for shop_a, finished\n"
    assert "self-test.zip" in dialog.file_note.text()
    dialog.copy_button.click()
    assert QGuiApplication.clipboard().text() == dialog.report.toPlainText()


@pytest.mark.parametrize(
    ("shop", "problem"),
    [
        ("", "Paste an eBay.de store link or a seller name first."),
        ("shop_a, shop_b", "Enter one store only."),
        ("https://example.com/shop", "example.com is not an eBay address"),
        ("busy", "Stop the running scan first."),
    ],
)
def test_problem_is_shown_and_a_new_try_possible(harness: Harness, shop: str, problem: str) -> None:
    dialog = open_dialog(harness.open(FakeController()), shop)
    dialog.start()
    wait_until(lambda: not dialog.running)
    assert dialog.status.text().startswith(problem)
    assert dialog.start_button.isEnabled()


def test_cancel_keeps_the_report_and_escape_closes_after_the_test(harness: Harness) -> None:
    window = harness.open(FakeController())
    dialog = open_dialog(window, "endless")
    dialog.start()
    assert dialog.close_button.text() == "Cancel Test"
    dialog.close_button.click()
    wait_until(lambda: not dialog.running)
    assert dialog.isVisible()
    assert "cancelled" in dialog.report.toPlainText()

    dialog.start()
    dialog.reject()
    assert dialog.isVisible()  # until the browser is closed
    wait_until(lambda: not dialog.isVisible())
    assert not dialog.running


def test_closing_the_program_cancels_the_test(harness: Harness) -> None:
    window = harness.open(FakeController())
    dialog = open_dialog(window, "endless")
    dialog.start()
    cancel = dialog._cancel
    assert cancel is not None
    window.close()
    assert cancel.is_set()


@pytest.mark.parametrize("state", [ScanState.RUNNING, ScanState.WAITING, ScanState.PAUSED])
def test_not_available_while_a_scan_is_active(harness: Harness, state: ScanState) -> None:
    controller = FakeController(rate=0)
    controller.add("shop", 1000, 10, state=state)
    window = harness.open(controller)
    assert not window.self_test_action.isEnabled()
    controller.set(1, state=ScanState.STOPPED)
    harness.settle(window)
    assert window.self_test_action.isEnabled()


def test_real_self_test_with_demo_products(
    harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(selftest, "data_dir", lambda: tmp_path)

    def demo(
        _shop: str,
        config: AppConfig,
        progress: Callable[[str, float], None],
        cancel: threading.Event,
    ) -> selftest.Report:
        return selftest.run("demo:100", config, progress=progress, cancel=cancel, demo=True)

    window = harness.open(FakeController())
    window._services = fake_services(self_test=demo)
    dialog = open_dialog(window, "any_shop")
    dialog.start()
    wait_until(lambda: not dialog.running, 60_000)
    assert "Products searched" in dialog.report.toPlainText()
    assert dialog._archive is not None
    assert dialog._archive.is_file()
