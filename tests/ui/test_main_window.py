from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from fake_controller import FakeController
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog
from ui_harness import Harness, pause, wait_until

from sourcefinder.config import AppConfig
from sourcefinder.models import (
    Decision,
    ExportFormat,
    Issue,
    MatchStatus,
    ResultQuery,
    ResultView,
    ScanState,
    SearchMode,
)
from sourcefinder.ui.main_window import DEMO_STORE, MainWindow
from sourcefinder.ui.settings_dialog import SettingsDialog


def calls(controller: FakeController, name: str) -> list[tuple[object, ...]]:
    return [call for call in controller.calls if call[0] == name]


# starting


def test_first_use_explains_and_offers_demo(harness: Harness) -> None:
    controller = FakeController()
    window = harness.open(controller)
    assert window.empty_demo.isVisible()
    assert not window.export_bar.isVisible() and not window.store_head.isVisible()
    window.empty_demo.click()
    wait_until(lambda: calls(controller, "start"))
    assert calls(controller, "start") == [("start", (DEMO_STORE,), True, SearchMode.CASCADE)]
    wait_until(lambda: "demo" in window.notices.notices)
    assert window.export_bar.isVisible() and window.stop_button.isVisible()


def test_start_passes_every_store_and_the_mode(harness: Harness) -> None:
    controller = FakeController()
    window = harness.open(controller)
    window.input.setPlainText("https://www.ebay.de/str/one\nhttps://www.ebay.de/str/two")
    window.mode._group.button(1).click()
    QTest.keyClick(window.input, Qt.Key.Key_Return)
    wait_until(lambda: calls(controller, "start"))
    expected = ("https://www.ebay.de/str/one", "https://www.ebay.de/str/two")
    assert calls(controller, "start") == [("start", expected, False, SearchMode.IMAGE)]
    wait_until(lambda: window.scope_box.currentText() == "Current scan, 2 stores")
    assert window.input.toPlainText() == ""


def test_mode_is_remembered(harness: Harness) -> None:
    window = harness.open(FakeController())
    window.mode._group.button(1).click()
    saved = harness.saved_configs[-1]
    assert saved.search.mode is SearchMode.IMAGE
    assert harness.open(FakeController(), saved).mode.value() is SearchMode.IMAGE


def test_wrong_input_starts_nothing(harness: Harness) -> None:
    controller = FakeController()
    window = harness.open(controller)
    window.input.setPlainText("https://www.amazon.de/dp/B0DEMO0001")
    window.start_button.click()
    assert window.input_hint.isVisible() and "amazon.de" in window.input_hint.text()
    window.input.setPlainText("x")
    assert not window.input_hint.isVisible()
    assert not calls(controller, "start")


# running


def test_controls_follow_the_scan(harness: Harness) -> None:
    controller = FakeController(rate=20)
    controller.add("shop", 100000, 50, state=ScanState.RUNNING)
    window = harness.open(controller)
    assert window.pause_button.text() == "Pause Scan" and window.stop_button.isEnabled()
    window.pause_button.click()
    wait_until(lambda: window.pause_button.text() == "Resume Scan")
    assert window.state_label.text().startswith("Paused")
    window.pause_button.click()
    wait_until(lambda: window.pause_button.text() == "Pause Scan")
    window.stop_button.click()
    wait_until(lambda: not window.stop_button.isEnabled())
    assert window.pause_button.text() == "Resume Scan" and window.pause_button.isEnabled()
    window.pause_button.click()
    wait_until(lambda: calls(controller, "resume")[-1] == ("resume", (1,)))


def test_figures_and_bar_add_up(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 1240, 610, state=ScanState.PAUSED)
    window = harness.open(controller)
    progress = controller.progress((1,))
    assert progress is not None
    assert window.figures["Products Discovered"].value() == "1,240"
    assert window.figures["Products Scanned"].value() == "610"
    assert window.figures["Amazon Matches"].value() == f"{progress.matches:,}"
    assert window.figures["Unique Amazon Links"].value() == f"{progress.unique_links:,}"
    assert sum(count for count, _ in window.bar._segments) == 610
    assert window.bar.value() == 1000 * 610 // 1240


def test_new_results_appear_during_a_scan(harness: Harness) -> None:
    controller = FakeController(rate=2000)
    controller.add("shop", 3000, 10, state=ScanState.RUNNING)
    window = harness.open(controller)
    first = window.model.rowCount()
    wait_until(lambda: window.model.rowCount() > first)
    wait_until(lambda: window.state_label.text().startswith("Scan complete"), 15000)
    assert window.model.rowCount() == 3000


# notices


def test_interrupted_scan_offers_to_resume(harness: Harness) -> None:
    controller = FakeController()
    message = "SourceFinder was closed during this scan."
    controller.add("shop", 1240, 612, state=ScanState.INTERRUPTED, message=message)
    window = harness.open(controller)
    window.show_results()
    assert "during this scan, data from" in window.state_label.text()
    notice = window.notices.notices["interrupted"]
    assert "612 of 1,240" in notice.text
    assert notice.actions == () and window.pause_button.text() == "Resume Scan"  # one is enough
    window.pause_button.click()
    wait_until(lambda: calls(controller, "resume") == [("resume", (1,))])
    wait_until(lambda: "interrupted" not in window.notices.notices)


def test_dismissed_notice_stays_away_but_a_new_event_shows(harness: Harness) -> None:
    controller = FakeController()
    controller.add("one", 100, 50, state=ScanState.INTERRUPTED)
    window = harness.open(controller)
    window.show_results()
    window.notices.dismiss(window.notices.notices["interrupted"])
    harness.settle(window)
    assert "interrupted" not in window.notices.notices
    controller.add("two", 100, 50, state=ScanState.INTERRUPTED)
    harness.settle(window)
    assert "The scan of two " in window.notices.notices["interrupted"].text


@pytest.mark.parametrize("state", [ScanState.RUNNING, ScanState.WAITING, ScanState.PAUSED])
def test_block_names_the_site_and_offers_a_way_on(harness: Harness, state: ScanState) -> None:
    controller = FakeController()
    text = "Google asked for a CAPTCHA."
    later = datetime.now().astimezone().replace(hour=14, minute=20)
    controller.add(
        "shop", 1000, 200, state=state, issue=Issue.BLOCKED, message=text, resumes_at=later
    )
    window = harness.open(controller)
    notice = window.notices.notices["issue"]
    waits = state is not ScanState.PAUSED
    running = state is ScanState.RUNNING
    rest = (
        "The search on Amazon goes on meanwhile. Only uncertain products need Google"
        if running
        else "Nothing else is left to do until then"
    )
    assert notice.text == text + (f" The next try is at 14:20. {rest}." if waits else "")
    if state is ScanState.PAUSED:
        assert notice.actions == ()
        window.pause_button.click()
        wait_until(lambda: calls(controller, "resume"))
        return
    assert [action.value for action in notice.actions] == ["Open Browser Window", "Try Again Now"]
    shown: list[bool] = []
    window._services = replace(window._services, show_browser=lambda: shown.append(True))
    window._act_on_notice(notice.actions[0], notice.scan_ids)
    assert shown == [True]
    window._act_on_notice(notice.actions[1], notice.scan_ids)
    wait_until(lambda: calls(controller, "resume") == [("resume", (1,))])


def test_a_store_that_does_not_exist_cannot_be_resumed(harness: Harness) -> None:
    controller = FakeController()
    controller.add("gone", 0, state=ScanState.FAILED, issue=Issue.INVALID_STORE)
    window = harness.open(controller)
    assert not window.pause_button.isEnabled()
    assert window.pause_button.text() == "Pause Scan"
    controller.set(1, issue=Issue.UNKNOWN)
    harness.settle(window)
    assert window.pause_button.isEnabled()
    assert window.pause_button.text() == "Resume Scan"


def test_engine_events_add_what_the_store_does_not_know(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 1000, 200, state=ScanState.WAITING)
    window = harness.open(controller)
    stored = controller.progress((1,))
    assert stored is not None
    assert "issue" not in window.notices.notices
    blocked = replace(
        stored, state=ScanState.WAITING, issue=Issue.BLOCKED, message="Amazon.de waits."
    )
    window._on_engine_event(blocked)
    harness.settle(window)
    assert window.notices.notices["issue"].text == "Amazon.de waits."
    assert window.state_label.text().startswith("Waiting")

    window._on_engine_event(
        replace(blocked, state=ScanState.RUNNING, issue=None, message="", eta_seconds=240)
    )
    harness.settle(window)
    assert "issue" not in window.notices.notices
    assert window.figures["Estimated Time Remaining"].value() == "4 min"

    # a saved pause is newer than the last event
    controller._scans[1].state = ScanState.PAUSED
    harness.settle(window)
    assert window.state_label.text().startswith("Paused")
    assert window.pause_button.text() == "Resume Scan"


def test_incomplete_scan_is_never_shown_as_complete(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 500, truncated=True)
    window = harness.open(controller)
    assert "Not every product of shop" in window.notices.notices["coverage"].text


def test_unsearched_products_can_be_searched_again(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 500, unsearched=23)
    window = harness.open(controller)
    notice = window.notices.notices["unsearched"]
    assert "23 products" in notice.text
    window._act_on_notice(notice.actions[0], notice.scan_ids)
    wait_until(lambda: calls(controller, "retry_failed") == [("retry_failed", 1)])


def test_a_second_look_that_was_not_possible_can_be_taken_later(harness: Harness) -> None:
    controller = FakeController()
    message = "23 uncertain products got no second look, because eBay did not let the app in."
    controller.add("shop", 500, second_look=23, message=message)
    window = harness.open(controller)
    notice = window.notices.notices["second look"]
    assert notice.text.startswith(message)
    assert message not in window.state_label.text()  # once is enough
    window._act_on_notice(notice.actions[0], notice.scan_ids)
    wait_until(lambda: calls(controller, "retry_failed") == [("retry_failed", 1)])


# review


def open_review(harness: Harness, controller: FakeController) -> MainWindow:
    window = harness.open(controller)
    window.tabs[ResultView.REVIEW].click()
    harness.settle(window)
    window.table.selectRow(0)
    wait_until(lambda: window.inspector.isVisible())
    return window


def test_approving_moves_to_the_next_product(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 400)
    window = open_review(harness, controller)
    before = window.model.rowCount()
    first, second = window.model.row_at(0), window.model.row_at(1)
    assert first is not None and second is not None
    window.inspector._approve.click()
    wait_until(lambda: window.inspector.listing_id == second.listing_id)
    assert window.model.rowCount() == before - 1
    assert controller.decisions[first.listing_id] == (Decision.APPROVED, first.asin)
    window.export_bar.action.click()  # Undo
    wait_until(lambda: window.model.rowCount() == before)
    assert first.listing_id not in controller.decisions


def test_keys_decide_and_the_last_product_closes_the_panel(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 40)
    window = open_review(harness, controller)
    window.table.setFocus()
    for _ in range(window.model.rowCount()):
        shown = window.inspector.listing_id
        QTest.keyClick(window.table, Qt.Key.Key_R)
        wait_until(
            lambda shown=shown: (
                window.inspector.listing_id != shown or not window.inspector.isVisible()
            )
        )
    assert window.model.rowCount() == 0
    wait_until(lambda: not window.inspector.isVisible())


def test_approval_during_a_scan_hits_the_shown_product(harness: Harness) -> None:
    controller = FakeController(rate=3000)
    controller.add("shop", 6000, 100, state=ScanState.RUNNING)
    window = open_review(harness, controller)
    approved = []
    for _ in range(8):
        shown = window.inspector.listing_id
        approved.append(shown)
        window.inspector.approve()
        wait_until(lambda shown=shown: window.inspector.listing_id != shown)
    assert [call[1] for call in calls(controller, "approve")] == approved
    assert len(set(approved)) == 8


def test_another_candidate_can_be_approved(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 400)
    window = open_review(harness, controller)
    window.inspector._next.click()
    candidate = window.inspector.candidate
    assert candidate is not None and candidate.asin.endswith("X")
    window.inspector.approve()
    wait_until(lambda: calls(controller, "approve"))
    assert calls(controller, "approve")[0][2] == candidate.asin


def test_a_link_can_be_pasted_for_a_missing_product(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 400)
    window = harness.open(controller)
    window.tabs[ResultView.NOT_FOUND].click()
    harness.settle(window)
    window.table.selectRow(0)
    wait_until(lambda: window.inspector.isVisible())
    listing_id = window.inspector.listing_id
    assert listing_id is not None
    window.inspector.finder.take("https://www.amazon.com/dp/B0ABCDEFGH")
    assert "amazon.com" in window.inspector.finder.message.text()
    window.inspector.finder.field.setText(
        "https://www.amazon.de/Lampe/dp/B0ABCDEFGH/ref=sr_1_1?tag=x"
    )
    wait_until(lambda: listing_id in controller.decisions)
    assert controller.decisions[listing_id] == (Decision.APPROVED, "B0ABCDEFGH")


def test_errors_can_be_retried(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 400)
    window = harness.open(controller)
    assert not window.retry_button.isVisible()
    window.tabs[ResultView.ERROR].click()
    harness.settle(window)
    assert window.retry_button.isVisible()
    window.retry_button.click()
    wait_until(lambda: window.model.rowCount() == 0)


# export


@pytest.mark.parametrize(
    ("fmt", "first"),
    [
        (ExportFormat.CSV, "https://www.amazon.de/dp/B0DEMO"),
        (ExportFormat.TXT, "https://www.amazon.de/dp/B0DEMO"),
        (ExportFormat.ASIN, "B0DEMO"),
    ],
)
def test_export_writes_the_shown_store(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fmt: ExportFormat, first: str
) -> None:
    controller = FakeController()
    controller.add("one", 300)
    controller.add("two", 200)
    window = harness.open(controller)
    target = tmp_path / "links.out"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args, **_kw: (str(target), ""))
    window.export(fmt)
    wait_until(lambda: "saved to links.out" in window.export_bar.message.text())
    lines = target.read_text("utf-8").splitlines()
    assert lines[0].startswith(first)
    assert len(lines) == len(set(lines)) == len(controller.links((2,)))


def test_header_option_is_saved_and_used(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    controller = FakeController()
    controller.add("one", 100)
    window = harness.open(controller)
    window.export_bar.header_action.trigger()
    assert harness.saved_configs[-1].export_header is True
    target = tmp_path / "links.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args, **_kw: (str(target), ""))
    window.export(ExportFormat.CSV)
    wait_until(target.exists)
    wait_until(lambda: "saved" in window.export_bar.message.text())
    assert target.read_text("utf-8").startswith("amazon_url\n")


def test_failed_export_says_so(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    controller = FakeController()
    controller.add("one", 100)
    window = harness.open(controller)
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args, **_kw: ("/nonexistent/dir/x.csv", "")
    )
    window.export(ExportFormat.CSV)
    wait_until(lambda: window.export_bar.message.text().startswith("Export not saved."))


def test_copy_all_links_of_all_stores_leaves_demo_out(harness: Harness) -> None:
    controller = FakeController()
    controller.add("one", 300)
    controller.add("two", 200)
    controller.add("invented", 200, demo=True)
    window = harness.open(controller)
    window._scope_chosen([scope.kind for scope in window._scopes].index("all"))
    harness.settle(window)
    window.export_bar.copy.click()
    wait_until(lambda: "copied" in window.export_bar.message.text())
    links = QGuiApplication.clipboard().text().split("\n")
    assert links == controller.links((1, 2))
    assert len(links) == len(set(links))


# large stores


def test_100_000_rows_load_only_what_is_visible(harness: Harness) -> None:
    controller = FakeController()
    controller.add("huge", 100_000)
    window = harness.open(controller)
    assert window.model.rowCount() == 100_000
    bar = window.table.verticalScrollBar()
    for position in (0.1, 0.5, 0.9, 1.0):
        bar.setValue(int(bar.maximum() * position))
        row = window.table.rowAt(10)
        wait_until(lambda row=row: window.model.row_at(row) is not None)
    last = window.model.row_at(99_999)
    assert last is not None and last.listing_id == "1-99999"
    assert window.model.cached_rows() <= 24 * 200


def test_fast_scrolling_does_not_queue_requests(harness: Harness) -> None:
    controller = FakeController(latency=0.05)
    controller.add("huge", 100_000)
    window = harness.open(controller)
    asked: list[int] = []
    original = controller.results

    def counting(query: ResultQuery, offset: int = 0, limit: int = 200) -> object:
        asked.append(offset)
        return original(query, offset, limit)

    controller.results = counting  # type: ignore[method-assign,assignment]
    bar = window.table.verticalScrollBar()
    for step in range(200):
        bar.setValue(bar.maximum() * step // 199)
        pause(1)
    wait_until(lambda: window.model.row_at(99_999) is not None)
    assert len(asked) < 40


# settings and closing


def test_settings_return_every_changed_value(harness: Harness) -> None:
    window = harness.open(FakeController())
    config = AppConfig()
    dialog = SettingsDialog(config, window)
    assert dialog.collect() == config
    dialog.threshold.setValue(95)
    dialog.images.setChecked(False)
    dialog.device.setCurrentIndex(1)
    assert not dialog.ocr.isEnabled()
    changed = dialog.collect()
    assert changed.matching == replace(
        config.matching, exact_threshold=95.0, image_matching_enabled=False, device="cuda"
    )
    window._apply_config(changed)
    assert harness.saved_configs == [changed]


def test_closing_shuts_the_engine_down_without_a_question_when_idle(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 50)
    window = harness.open(controller)

    def unexpected() -> bool:
        raise AssertionError("asked although nothing is running")

    window._confirm_close = unexpected  # type: ignore[method-assign]
    assert window.close()
    assert calls(controller, "shutdown")


def test_running_scan_asks_before_closing(harness: Harness) -> None:
    controller = FakeController(rate=20)
    controller.add("shop", 5000, 10, state=ScanState.RUNNING)
    window = harness.open(controller)
    window._confirm_close = lambda: False  # type: ignore[method-assign]
    assert not window.close()
    assert not calls(controller, "shutdown")
    window._confirm_close = lambda: True  # type: ignore[method-assign]


def test_failing_controller_is_reported_and_the_window_recovers(harness: Harness) -> None:
    controller = FakeController()
    controller.add("shop", 50)
    window = harness.open(controller)
    original = controller.scans

    def broken() -> object:
        raise OSError("disk")

    controller.scans = broken  # type: ignore[method-assign,assignment]
    window.refresh()
    wait_until(lambda: "did not work" in window.export_bar.message.text())
    controller.scans = original  # type: ignore[method-assign]
    harness.settle(window)
    assert window.model.rowCount() == 50
    row = window.model.row_at(0)
    assert row is not None and isinstance(row.status, MatchStatus)


def test_only_browsers_that_are_there_can_be_chosen(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sourcefinder.ui.settings_dialog.installed", lambda: {"edge": Path("e"), "brave": Path("b")}
    )
    dialog = SettingsDialog(AppConfig())
    box = dialog.browser
    assert [box.itemText(i) for i in range(box.count())] == ["Automatic", "Microsoft Edge", "Brave"]
    assert dialog.collect().browser == AppConfig().browser
    box.setCurrentIndex(2)
    config = dialog.collect()
    assert config.browser.program == "brave"

    # Uninstalled since then: the choice stays visible until the user changes it.
    monkeypatch.setattr("sourcefinder.ui.settings_dialog.installed", dict)
    dialog = SettingsDialog(config)
    assert dialog.browser.currentText() == "Brave (not found)"
    assert dialog.collect() == config


def test_rarely_used_settings_are_out_of_the_way(harness: Harness) -> None:
    config = AppConfig()
    chosen = replace(config, matching=replace(config.matching, exact_threshold=97.0))
    dialog = SettingsDialog(
        replace(chosen, browser=replace(config.browser, amazon_pause=9.0)),
        harness.open(FakeController()),
    )
    dialog.show()
    assert dialog.browser.isVisible() and not dialog.pauses["Amazon"].isVisible()
    dialog.toggle.click()
    assert dialog.pauses["Amazon"].isVisible() and dialog.pauses["Amazon"].value() == 9
    dialog.restore_defaults()
    assert dialog.collect() == config
    dialog.close()


def test_the_first_export_starts_in_the_folder_of_the_app(
    harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, asked = tmp_path / "links", []
    controller = FakeController()
    controller.add("shop", 100)
    config = replace(AppConfig(), queue=replace(AppConfig().queue, folder=str(folder)))
    window = harness.open(controller, config)

    def choose(_parent: object, _title: str, path: str, _kind: str) -> tuple[str, str]:
        asked.append(Path(path))
        return "", ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    window.export_bar.export.click()
    assert asked[0].parent == folder and folder.is_dir()
    window._set_setting("export_folder", str(tmp_path))
    window.export_bar.export.click()
    assert asked[1].parent == tmp_path


def test_each_list_shows_only_columns_that_tell_something(harness: Harness) -> None:
    controller = FakeController(rate=0)
    controller.add("shop", 400)
    window = harness.open(controller)
    window.resize(1280, 820)
    table = window.table

    def headers(view: ResultView) -> list[str]:
        window.tabs[view].click()
        harness.settle(window)
        shown = [c for c in range(window.model.columnCount()) if not table.isColumnHidden(c)]
        return [window.model.headerData(c, Qt.Orientation.Horizontal) for c in shown]

    assert len(headers(ResultView.ALL)) == 5
    assert headers(ResultView.NOT_FOUND) == ["eBay product title", "Match status"]
    assert headers(ResultView.ERROR) == ["eBay product title", "Reason", "Match status"]
    row = window.model.row_at(0)
    assert row is not None and row.error
    assert window.model.index(0, 1).data() == row.error
    assert len(headers(ResultView.LINKS)) == 5
