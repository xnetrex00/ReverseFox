"""What the window offers and says when a store is scanned a second time."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fake_controller import FakeController
from PySide6.QtWidgets import QFileDialog, QMessageBox
from ui_harness import Harness, pause, wait_until

from sourcefinder.config import AppConfig
from sourcefinder.models import ExportFormat, QueueReport, ScanState, SearchMode
from sourcefinder.ui.main_window import MainWindow
from sourcefinder.ui.notices import queue_notice
from sourcefinder.ui.settings_dialog import SettingsDialog


def answer(monkeypatch: pytest.MonkeyPatch, wanted: str) -> list[str]:
    """Press the button named ``wanted`` in the next question. Returns what was asked."""
    asked: list[str] = []

    def exec_(box: QMessageBox) -> int:
        asked.append(f"{box.text()} {box.informativeText()}")
        monkeypatch.setattr(
            QMessageBox,
            "clickedButton",
            lambda box: next(b for b in box.buttons() if b.text() == wanted),
        )
        return 0

    monkeypatch.setattr(QMessageBox, "exec", exec_)
    return asked


def rescanned(harness: Harness, **values: object) -> tuple[FakeController, MainWindow]:
    controller = FakeController(rate=0)
    controller.add("one", 300, outdated=True)
    controller.add("one", 300, **values)
    return controller, harness.open(controller)


def test_check_for_new_products(harness: Harness) -> None:
    controller, window = rescanned(harness, mode=SearchMode.IMAGE)
    window.input.setPlainText("https://www.ebay.de/str/another")
    window.rescan_action.trigger()
    wait_until(lambda: controller.calls)
    assert controller.calls == [("start", ("one",), False, SearchMode.IMAGE)]
    pause(50)
    assert window.input.toPlainText() == "https://www.ebay.de/str/another"


def test_searching_everything_again_is_asked_first(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, window = rescanned(harness)
    asked = answer(monkeypatch, "Cancel")
    window.full_action.trigger()
    pause(50)
    assert controller.calls == [] and "all products of one again" in asked[0]
    answer(monkeypatch, "Search All Again")
    window.full_action.trigger()
    wait_until(lambda: controller.calls)
    assert controller.calls == [("start", ("one",), False, SearchMode.CASCADE, "full")]


def test_a_running_or_mixed_scope_cannot_be_rescanned(harness: Harness) -> None:
    controller = FakeController(rate=0)
    controller.add("one", 300)
    controller.add("two", 300, 10, state=ScanState.RUNNING)
    window = harness.open(controller)
    actions = (window.rescan_action, window.full_action, window.delete_action)
    assert not any(a.isEnabled() for a in actions)
    kinds = [scope.kind for scope in window._scopes]
    window._scope_chosen(kinds.index("all"))
    harness.settle(window)
    assert not any(a.isEnabled() for a in actions)
    window._scope_chosen([s.title for s in window._scopes].index("one"))
    harness.settle(window)
    assert all(a.isEnabled() for a in actions)


def test_the_state_line_says_how_much_is_unchanged(harness: Harness) -> None:
    _, window = rescanned(harness, reused=280)
    assert "280 unchanged," in window.state_label.text()


def test_all_stores_counts_every_store_once(harness: Harness) -> None:
    controller, window = rescanned(harness)
    assert [s.kind for s in window._scopes] == ["scan", "scan"]  # one store, scanned twice
    controller.add("two", 200)
    harness.settle(window)
    scopes = {s.kind: s for s in window._scopes}
    assert (scopes["all"].title, scopes["all"].scan_ids) == ("All stores, 2", (3, 2))


def test_an_interrupted_scan_that_was_replaced_is_no_news(harness: Harness) -> None:
    controller = FakeController(rate=0)
    controller.add("one", 300, 50, state=ScanState.INTERRUPTED, outdated=True)
    controller.add("one", 300)
    assert "interrupted" not in harness.open(controller).notices.notices


def test_only_new_links_are_exported(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    controller, window = rescanned(harness)
    total = len(controller.links((2,)))
    controller.set(2, exported=total - 7)
    harness.settle(window)
    bar = window.export_bar
    assert bar.message.text().startswith("7 new links ready to export")
    names: list[str] = []

    def choose(_parent: object, _title: str, name: str, _kind: str) -> tuple[str, str]:
        names.append(Path(name).name)
        return str(tmp_path / f"{len(names)}.csv"), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    bar.export.click()
    wait_until(lambda: bar.message.text() == "7 new links saved to 1.csv")
    assert len((tmp_path / "1.csv").read_text("utf-8").split()) == 7
    bar.all_action.trigger()
    wait_until(lambda: bar.message.text() == f"{total} links saved to 2.csv")
    assert names[0].startswith("new-amazon-links-one-")
    assert names[1].startswith("amazon-links-one-")


def test_without_new_links_the_rest_can_still_be_exported(harness: Harness) -> None:
    controller, window = rescanned(harness)
    controller.set(2, exported=len(controller.links((2,))))
    harness.settle(window)
    bar = window.export_bar
    assert bar.message.text().startswith("No new links since the last export")
    assert not bar.export.isEnabled()
    assert bar.more.isEnabled() and bar.copy.isEnabled()
    assert bar.all_action.isVisible() and bar.all_action.isEnabled()
    assert not bar.txt_action.isEnabled()
    window.export(ExportFormat.CSV)  # Ctrl+S does nothing either
    assert controller.calls == []


def test_a_first_scan_looks_as_before(harness: Harness) -> None:
    controller = FakeController(rate=0)
    controller.add("one", 300)
    window = harness.open(controller)
    assert "unique links ready to export" in window.export_bar.message.text()
    assert not window.export_bar.all_action.isVisible()
    assert "unchanged" not in window.state_label.text()


def test_all_links_when_the_setting_is_off(harness: Harness) -> None:
    controller = FakeController(rate=0)
    controller.add("one", 300, exported=100)
    window = harness.open(controller, AppConfig(export_new_only=False))
    links = len(controller.links((1,)))
    assert window.export_bar.message.text().startswith(f"{links} unique links ready to export")
    assert not window.export_bar.all_action.isVisible()


def test_settings(harness: Harness) -> None:
    dialog = SettingsDialog(AppConfig())
    assert (dialog.retry_days.value(), dialog.new_only.isChecked()) == (30, True)
    dialog.retry_days.setValue(90)
    dialog.new_only.setChecked(False)
    config = dialog.collect()
    assert (config.engine.reuse_no_match_days, config.export_new_only) == (90, False)


def test_the_queue_says_when_nothing_was_new() -> None:
    controller = FakeController(rate=0)
    controller.add("one", 100)
    scans, now = controller.scans(), datetime.now(UTC)
    nothing = queue_notice(QueueReport(1, (1,), finished_at=now), scans, AppConfig())
    assert nothing is not None
    assert nothing.text == "one is done. There were no new links, so no file was saved."
    some = queue_notice(QueueReport(1, (1,), "/x/a.csv", 5, finished_at=now), scans, AppConfig())
    assert some is not None and some.text == "one is done. 5 new links saved in a.csv."


def test_deleting_says_what_stays(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    _, window = rescanned(harness)
    asked = answer(monkeypatch, "Keep")
    window.delete_action.trigger()
    window._scope_chosen(1)  # the older scan
    harness.settle(window)
    window.delete_action.trigger()
    assert "The next scan of this store has to search its products again" in asked[0]
    assert "The newer scan of this store stays" in asked[1]
    assert all("approvals and rejections" in text for text in asked)
