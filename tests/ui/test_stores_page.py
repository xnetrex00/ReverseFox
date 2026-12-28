"""The list of stores: what it shows, and going on with a store on another day."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fake_controller import FakeController
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from ui_harness import Harness, wait_until

from sourcefinder.app import create_controller
from sourcefinder.config import AppConfig
from sourcefinder.models import Issue, ScanState, SearchMode
from sourcefinder.ui.main_window import MainWindow

NOW = datetime.now(UTC)


def next_day(rate: int = 0) -> FakeController:
    controller = FakeController(rate=rate)
    controller.add("finished", 1240, created=NOW - timedelta(days=3))
    controller.add("large", 11_000, 3_300, state=ScanState.INTERRUPTED, created=NOW)
    controller.add("older", 5_200, 2_860, state=ScanState.STOPPED, created=NOW - timedelta(days=1))
    return controller


def names(window: MainWindow) -> list[str]:
    rows = window.stores_page.rows.values()
    return [r.name.text() for r in sorted(rows, key=lambda row: row.y())]


# what is shown


def test_the_app_opens_with_the_unfinished_stores(harness: Harness) -> None:
    window = harness.open(next_day())
    page = window.stores_page
    assert page.isVisible() and not window.results_page.isVisible()
    assert names(window) == ["large", "older", "finished"]
    large, finished = page.rows[2], page.rows[1]
    assert (large.share.text(), large.state.text()[:8]) == ("30%", "Stopped,")
    assert large.amounts.text().startswith("3,300 of 11,000 products")
    assert large.resume.isVisible() and not finished.resume.isVisible()
    assert window.notices.notices == {}  # the list says it already


def test_the_app_opens_with_the_results_if_all_is_done(harness: Harness) -> None:
    controller = FakeController()
    controller.add("one", 10)
    controller.add("two", 10, 5, state=ScanState.STOPPED, demo=True)
    controller.add("typo", 0, state=ScanState.FAILED, issue=Issue.INVALID_STORE)
    window = harness.open(controller)
    assert window.results_page.isVisible() and window.stores_button.isVisible()


def test_no_percentage_before_the_size_is_known(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = next_day()
    measure = controller._progress
    monkeypatch.setattr(
        controller, "_progress", lambda scans: replace(measure(scans), discovery_done=False)
    )
    row = harness.open(controller).stores_page.rows[2]
    assert row.share.text() == "" and row.bar.value() == 0
    assert row.amounts.text().startswith("3,300 scanned, 11,000 found so far")


# going on


def test_resume_from_the_list(harness: Harness) -> None:
    controller = next_day(rate=20)
    window = harness.open(controller)
    row = window.stores_page.rows[3]
    row.resume.click()
    wait_until(lambda: row.pause.isVisible())
    assert ("resume", (3,)) in controller.calls
    assert names(window)[0] == "large"  # rows do not jump under the mouse
    window.show_results()
    harness.settle(window)
    assert window.scope_box.currentText() == "older"


def test_open_a_store_and_go_back(harness: Harness) -> None:
    window = harness.open(next_day())
    window.show_stores()
    QTest.mouseClick(window.stores_page.rows[1], Qt.MouseButton.LeftButton)
    harness.settle(window)
    assert window.results_page.isVisible() and window.scope_box.currentText() == "finished"
    assert window.full_action.isEnabled()
    window.stores_button.click()
    assert window.stores_page.isVisible()
    assert not window.full_action.isEnabled()  # it would act on a store that is out of sight
    QTest.keyClick(window.stores_page.rows[2], Qt.Key.Key_Return)
    harness.settle(window)
    assert window.results_page.isVisible() and window.scope_box.currentText() == "large"


@pytest.mark.parametrize("text", ["LARGE", "https://www.ebay.de/usr/large?_trksid=p1"])
def test_the_link_of_an_unfinished_store_goes_on_with_it(harness: Harness, text: str) -> None:
    controller = next_day()
    window = harness.open(controller)
    window.input.setPlainText(text)
    window.start_scan()
    wait_until(lambda: window.results_page.isVisible())
    assert ("resume", (2,)) in controller.calls
    assert not [call for call in controller.calls if call[0] == "start"]
    assert window.export_bar.message.text() == "large goes on where it stopped, at 30%"


def test_when_a_link_starts_a_new_scan(harness: Harness) -> None:
    controller = next_day()
    window = harness.open(controller)
    window.input.setPlainText("finished\nolder\nanother")
    window.start_scan()
    wait_until(lambda: window.results_page.isVisible())
    (start,) = [call for call in controller.calls if call[0] == "start"]
    assert start[1] == ("finished", "another") and ("resume", (3,)) in controller.calls

    controller.set(2, mode=SearchMode.IMAGE)
    harness.settle(window)
    window.input.setPlainText("large")
    window.start_scan()  # in the other search mode it is another question
    wait_until(lambda: len([c for c in controller.calls if c[0] == "start"]) == 2)


# with the real engine


def test_close_in_the_middle_and_go_on_the_next_day(app: QApplication, harness: Harness) -> None:
    database = harness.folder / "test.db"
    window = harness.open(create_controller(AppConfig(), database=database))  # type: ignore[arg-type]
    window._start(["demo:600"], demo=True)
    wait_until(lambda: window._progress is not None and window._progress.scanned > 50, 30_000)
    window.close()

    controller = create_controller(AppConfig(), database=database)
    window = harness.open(controller)  # type: ignore[arg-type]
    window.show_stores()
    harness.settle(window)
    ((scan_id, row),) = window.stores_page.rows.items()
    before = controller.scans()[0].progress
    assert before.state is ScanState.INTERRUPTED and before.scanned > 50
    assert row.resume.isVisible()
    row.resume.click()
    wait_until(lambda: controller.scans()[0].progress.state is ScanState.COMPLETED, 60_000)
    end = controller.scans()[0].progress
    assert (end.state, end.scanned) == (ScanState.COMPLETED, 600)
    assert len(controller.scans()) == 1 and scan_id == controller.scans()[0].scan_id


def test_all_unfinished_stores_go_on_with_one_click(harness: Harness) -> None:
    controller = next_day()
    controller.add("demo", 50, 10, state=ScanState.STOPPED, demo=True)
    window = harness.open(controller)
    page = window.stores_page
    assert page.resume_all.isVisible()
    page.resume_all.click()
    wait_until(lambda: any(call[0] == "resume" for call in controller.calls))
    asked = next(call[1] for call in controller.calls if call[0] == "resume")
    assert set(asked) == {2, 3}
    wait_until(lambda: not page.resume_all.isVisible())


def test_a_finished_store_is_scanned_again_from_the_list(harness: Harness) -> None:
    controller = next_day()
    window = harness.open(controller)
    page = window.stores_page
    assert page.rows[1].again.isVisible() and not page.rows[2].again.isVisible()
    page.rows[1].again.click()
    wait_until(lambda: any(call[0] == "start" for call in controller.calls))
    harness.settle(window)
    assert page.isVisible() and names(window)[0] == "finished"
