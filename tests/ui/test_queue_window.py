"""Several stores in the window: the queue list, what is shown in the morning, notifications."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fake_controller import FakeController
from PySide6.QtCore import Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QWidget
from ui_harness import Harness, wait_until

from sourcefinder.app import create_controller
from sourcefinder.config import AppConfig, QueueConfig, default_csv_folder
from sourcefinder.models import Issue, QueueReport, ScanState
from sourcefinder.ui import theme
from sourcefinder.ui.main_window import MainWindow
from sourcefinder.ui.notices import Action, Notice
from sourcefinder.ui.notify import Notifier
from sourcefinder.ui.settings_dialog import SettingsDialog

NOW = datetime.now(UTC)
CSV = str(Path("somewhere") / "amazon-links-2026-12-27_23-05-00.csv")


def night() -> FakeController:
    """The middle of a night with five stores."""
    controller = FakeController(rate=0)
    controller.add("done-shop", 1240)
    controller.add("typo-shop", 0, state=ScanState.FAILED, issue=Issue.INVALID_STORE)
    controller.add("running-shop", 800, 400, state=ScanState.RUNNING)
    controller.add(
        "blocked-shop", 300, 250, state=ScanState.QUEUED, issue=Issue.BLOCKED, message="Google …"
    )
    controller.add("next-shop", 0, state=ScanState.QUEUED)
    controller.report = QueueReport(1, (1, 2, 3, 4, 5), CSV, 768)
    return controller


def morning(**changes: object) -> FakeController:
    controller = FakeController()
    controller.add("shop-a", 1240)
    controller.add("shop-b", 500)
    report = QueueReport(1, (1, 2), CSV, 1070, finished_at=NOW)
    controller.report = replace(report, **changes)  # type: ignore[arg-type]
    return controller


def queue_notices(window: MainWindow) -> list[Notice]:
    return [n for key, n in window.notices.notices.items() if key.startswith("queue")]


class Recorder:
    def __init__(self) -> None:
        self.told: list[tuple[str, str]] = []

    def tell(self, title: str, text: str) -> None:
        self.told.append((title, text))


# the list


def test_list_says_what_every_store_does(harness: Harness) -> None:
    window = harness.open(night())
    window.queue_button.click()
    dialog = window._queue_dialog
    assert dialog is not None and dialog.isVisible()
    assert dialog.heading.text() == "2 of 5 stores finished"
    states = {row.name.text(): row.state.text() for row in dialog._rows.values()}
    assert states == {
        "done-shop": "Done",
        "typo-shop": "Not found on eBay",
        "running-shop": "Scanning, 50%",
        "blocked-shop": "Waiting for a blocked website",
        "next-shop": "Waiting to start",
    }
    assert "768 links saved so far" in dialog.file.text()
    assert [row.remove.isVisible() for row in dialog._rows.values()] == [False] * 3 + [True] * 2


def test_list_follows_the_scan_and_removes_stores(harness: Harness) -> None:
    controller = night()
    window = harness.open(controller)
    window.show_queue()
    dialog = window._queue_dialog
    assert dialog is not None
    controller.set(3, state=ScanState.WAITING, resumes_at=NOW + timedelta(days=3))
    wait_until(lambda: dialog._rows[3].state.text().startswith("Waiting, next try on"))
    dialog._rows[5].remove.click()
    wait_until(lambda: 5 not in dialog._rows)
    assert ("drop", 5) in controller.calls
    assert set(dialog._rows) == {1, 2, 3, 4}


@pytest.mark.parametrize("font_size", [13, 22])
def test_long_texts_do_not_push_the_button_out(harness: Harness, font_size: int) -> None:
    controller = FakeController(rate=0)
    controller.add("a-seller-with-a-name-of-sixty-four-characters-the-longest-there-is", 10)
    controller.add("b" * 64, 10, 5, state=ScanState.QUEUED, issue=Issue.BLOCKED)
    controller.report = QueueReport(1, (1, 2))
    window = harness.open(controller)
    window.show_queue()
    harness.settle(window)
    dialog = window._queue_dialog
    assert dialog is not None
    for text in dialog.area.findChildren(QLabel):  # other computers have other fonts
        text.setFont(theme.font(font_size))
    harness.settle(window)
    row, view = dialog._rows[2], dialog.area.viewport()
    assert row.remove.isVisible()
    assert row.remove.mapTo(view, row.remove.rect().bottomRight()).x() <= view.width()
    assert row.name.width() > 40 and row.state.width() > 40  # both can still be told apart


def test_one_store_needs_no_list(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 10)
    window = harness.open(controller)
    assert not window.queue_button.isVisible()
    controller.report = QueueReport(1, (1,), finished_at=NOW)
    harness.settle(window)
    assert not window.queue_button.isVisible()


def test_a_store_that_was_put_back_does_not_wait_to_start(harness: Harness) -> None:
    controller = FakeController(rate=0)
    controller.add("shop", 300, 250, state=ScanState.QUEUED, issue=Issue.BLOCKED, message="Google")
    window = harness.open(controller)
    assert window.state_label.text().startswith("Continues later")


# the end


def test_the_morning_after(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    controller = morning()
    window = harness.open(controller)
    (notice,) = queue_notices(window)
    assert notice.text == (
        "All 2 stores are done. 1,070 new links saved in amazon-links-2026-12-27_23-05-00.csv."
    )
    assert notice.actions == (Action.FOLDER, Action.QUEUE)
    window._act_on_notice(Action.FOLDER, notice.scan_ids)
    assert Path(opened[0]).name == "somewhere"

    window.notices.dismiss(notice)
    harness.settle(window)
    assert queue_notices(window) == []
    # A later run over the same stores is news again.
    controller.report = replace(controller.report, finished_at=NOW + timedelta(hours=1))  # type: ignore[type-var]
    harness.settle(window)
    assert len(queue_notices(window)) == 1


def test_failed_stores_are_named(harness: Harness) -> None:
    controller = morning(path=None, links=0)
    controller.set(2, state=ScanState.FAILED, message="Garbage", issue=Issue.UNKNOWN)
    (notice,) = queue_notices(harness.open(controller))
    assert notice.text == (
        "1 of 2 stores is done. shop-b could not be scanned."
        " There were no new links, so no file was saved."
    )
    assert notice.tone == "warn"


def test_a_file_that_could_not_be_saved_is_no_secret(harness: Harness) -> None:
    controller = morning(path=None, links=0, error="D:\\Links cannot be written to: full")
    (notice,) = queue_notices(harness.open(controller))
    assert "could not be saved, so please export it. D:\\Links" in notice.text
    assert notice.actions == (Action.QUEUE,)


def test_nothing_is_claimed_before_the_end_or_for_a_demo(harness: Harness) -> None:
    assert queue_notices(harness.open(morning(finished_at=None))) == []
    controller = morning()
    for scan_id in (1, 2):
        controller.set(scan_id, demo=True)
    assert queue_notices(harness.open(controller)) == []


# notifications


def test_the_end_is_announced_once(harness: Harness) -> None:
    controller = morning(finished_at=None)
    window = harness.open(controller)
    window.notifier = recorder = Recorder()  # type: ignore[assignment]
    harness.settle(window)
    assert recorder.told == []
    controller.report = replace(controller.report, finished_at=NOW)  # type: ignore[type-var]
    harness.settle(window)
    harness.settle(window)
    ((title, text),) = recorder.told
    assert title == "SourceFinder is done" and "1,070 new links" in text


def test_trouble_is_announced_once_per_queue(harness: Harness) -> None:
    controller = night()
    window = harness.open(controller)
    window.notifier = recorder = Recorder()  # type: ignore[assignment]
    message = "Google asks for a CAPTCHA."
    for state in (ScanState.WAITING, ScanState.RUNNING, ScanState.WAITING):
        issue = Issue.BLOCKED if state is ScanState.WAITING else None
        controller.set(3, state=state, issue=issue, message=message if issue else "")
        harness.settle(window)
    assert recorder.told == [("SourceFinder needs you", message)]
    controller.set(3, state=ScanState.PAUSED, issue=Issue.NOT_CONFIGURED, message="No browser")
    harness.settle(window)
    assert recorder.told[1:] == [("SourceFinder needs you", "No browser")]


def test_no_notification_while_the_app_is_in_front(
    app: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    alerts: list[QWidget] = []
    monkeypatch.setattr(QApplication, "alert", lambda window, *_: alerts.append(window))
    window, in_front = QWidget(), True
    notifier = Notifier(window, lambda: in_front)
    notifier.tell("Done", "All stores")
    assert alerts == []
    in_front = False
    notifier.tell("Done", "All stores")
    assert alerts == [window]


# settings


def test_settings_for_unattended_scans(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    dialog = SettingsDialog(AppConfig())
    assert dialog.csv_folder.path() == default_csv_folder()
    assert dialog.collect().queue == QueueConfig()  # the default is not written down as a choice
    chosen = str(harness.folder)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: chosen)
    dialog.csv_folder._choose()
    dialog.keep_awake.setChecked(False)
    assert dialog.collect().queue == QueueConfig(True, chosen, False)
    dialog.save_csv.setChecked(False)
    assert not dialog.csv_folder.isEnabled()
    assert SettingsDialog(dialog.collect()).csv_folder.path() == harness.folder


# with the real engine


def test_two_demo_stores_from_start_to_the_end(app: QApplication, harness: Harness) -> None:
    controller = create_controller(
        AppConfig(), database=harness.folder / "test.db", csv_folder=harness.folder / "csv"
    )
    window = harness.open(controller)  # type: ignore[arg-type]
    window.notifier = recorder = Recorder()  # type: ignore[assignment]
    window._start(["demo:30", "demo:40"], demo=True)
    wait_until(lambda: window.queue_button.isVisible())
    window.show_queue()
    dialog = window._queue_dialog
    assert dialog is not None
    wait_until(lambda: dialog.heading.text() == "2 of 2 stores finished", 30_000)
    assert [row.state.text() for row in dialog._rows.values()] == ["Done", "Done"]
    assert not (harness.folder / "csv").exists()  # invented links are never saved
    assert recorder.told == [] and queue_notices(window) == []
    assert dialog.windowFlags() & Qt.WindowType.Dialog
