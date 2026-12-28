"""Going through a long review list quickly, without deciding anything by accident."""

from __future__ import annotations

import pytest
from fake_controller import FakeController
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from ui_harness import Harness, pause, wait_until

from sourcefinder.models import Decision, Evidence, ResultView, ScanState, Verdict
from sourcefinder.ui.inspector import agrees_fully
from sourcefinder.ui.main_window import AHEAD, MainWindow


def open_review(harness: Harness, controller: FakeController) -> MainWindow:
    window = harness.open(controller)
    window.tabs[ResultView.REVIEW].click()
    wait_until(lambda: window.inspector.isVisible())
    return window


def shop(products: int = 400) -> FakeController:
    controller = FakeController(rate=0)
    controller.add("shop", products)
    return controller


def test_review_opens_its_first_product_ready_for_the_keys(harness: Harness) -> None:
    controller = shop()
    window = open_review(harness, controller)
    first = window.model.row_at(0)
    assert first is not None and window.inspector.listing_id == first.listing_id
    assert window.table.hasFocus()
    QTest.keyClick(window.table, Qt.Key.Key_A)
    wait_until(lambda: window.inspector.listing_id not in (None, first.listing_id))
    assert controller.decisions[first.listing_id][0] is Decision.APPROVED


def test_other_lists_do_not_open_a_product(harness: Harness) -> None:
    window = harness.open(shop())
    window.tabs[ResultView.LINKS].click()
    harness.settle(window)
    assert not window.inspector.isVisible()


def test_a_closed_panel_decides_nothing(harness: Harness) -> None:
    controller = shop()
    window = open_review(harness, controller)
    QTest.keyClick(window.table, Qt.Key.Key_Escape)
    assert not window.inspector.isVisible()
    for key in (Qt.Key.Key_A, Qt.Key.Key_R):
        QTest.keyClick(window.table, key)
    pause(100)
    assert controller.decisions == {}


def test_a_second_key_press_does_not_change_the_decision(harness: Harness) -> None:
    controller = shop()
    window = open_review(harness, controller)
    first = window.inspector.listing_id
    QTest.keyClick(window.table, Qt.Key.Key_A)
    QTest.keyClick(window.table, Qt.Key.Key_R)  # before the next product is there
    wait_until(lambda: window.inspector.listing_id != first)
    assert [call[0] for call in controller.calls if call[0] in ("approve", "reject")] == ["approve"]


def test_a_failed_decision_can_be_repeated(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = shop()
    window = open_review(harness, controller)
    first = window.inspector.listing_id

    def fails(_listing_id: str, _asin: str) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(controller, "approve", fails)
        window.inspector.approve()
        wait_until(lambda: "did not work" in window.export_bar.message.text())
    assert window.inspector.listing_id == first
    window.inspector.approve()
    wait_until(lambda: window.inspector.listing_id != first)


def test_approve_all_closes_the_panel(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    window = open_review(harness, shop())
    monkeypatch.setattr(window, "_confirm_all", lambda _decision, _count: True)
    window.approve_all_button.click()
    wait_until(lambda: window.model.rowCount() == 0)
    assert not window.inspector.isVisible() and not window.approve_all_button.isVisible()
    count = len(window._controller.decisions)
    window.undo_all_button.click()
    wait_until(lambda: window.model.rowCount() == count)


def test_the_next_pictures_are_there_before_their_turn(harness: Harness) -> None:
    window = open_review(harness, shop())
    rows = [window.model.row_at(place) for place in range(1, AHEAD + 1)]
    items = [window._controller.detail(r.scan_id, r.listing_id) for r in rows if r is not None]
    urls = {item.listing.image_urls[0] for item in items if item and item.listing.image_urls}
    assert urls
    wait_until(lambda: urls <= window.images._cache.keys())


@pytest.mark.parametrize("size", [(1280, 638), (1366, 700), (1536, 790), (1920, 1000)])
def test_both_pictures_and_the_first_reason_need_no_scrolling(
    harness: Harness, size: tuple[int, int]
) -> None:
    controller = FakeController(rate=0)
    controller.add("shop", 11_000, 3_850, state=ScanState.RUNNING)
    window = harness.open(controller)
    window.setGeometry(0, 0, *size)
    window.tabs[ResultView.REVIEW].click()
    wait_until(lambda: window.inspector.isVisible())
    pause(50)
    panel = window.inspector
    bottom = panel._actions.mapTo(window, QPoint(0, 0)).y()
    reason = panel._reasons_layout.itemAt(2).widget()
    for widget in (panel._ebay_picture, panel._amazon_picture, reason):
        area = QRect(widget.mapTo(window, QPoint(0, 0)), widget.size())
        assert window.rect().contains(area) and area.bottom() < bottom, widget
    assert panel._ebay_picture.width() >= 140


def test_the_smallest_window_cuts_no_filter_off(harness: Harness) -> None:
    controller = FakeController(rate=0)
    controller.add("a-store-with-quite-a-long-name-on-ebay", 11_000)
    window = harness.open(controller)
    window.resize(MainWindow.MINIMUM)
    pause(50)
    assert not window.filter_row.wrapped
    window.tabs[ResultView.REVIEW].click()
    wait_until(lambda: window.inspector.isVisible())
    pause(50)
    assert window.size() == MainWindow.MINIMUM and window.filter_row.wrapped
    for widget in (*window.tabs.values(), window.approve_all_button, window.reject_all_button):
        right = widget.mapTo(window.filter_row, QPoint(widget.width(), 0)).x()
        assert right <= window.filter_row.width() and widget.width() >= widget.sizeHint().width()


def test_what_simply_agrees_is_told_apart_from_what_almost_does() -> None:
    assert agrees_fully(Evidence("Brand", 1.0, Verdict.SUPPORT))
    assert not agrees_fully(Evidence("Pictures", 0.9, Verdict.SUPPORT))
    assert not agrees_fully(Evidence("Colour", 1.0, Verdict.CONFLICT))
    assert not agrees_fully(Evidence("Search", None, Verdict.SUPPORT))


def test_focus_alone_opens_no_product(harness: Harness) -> None:
    """Qt makes the first row current when the table gets the focus, also on Alt+Tab."""
    window = harness.open(shop())
    window.input.setFocus()
    window.table.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
    pause(80)
    assert window.table.hasFocus() and not window.inspector.isVisible()
    QTest.keyClick(window.table, Qt.Key.Key_Down)
    wait_until(lambda: window.inspector.isVisible())
    assert window.table.currentIndex().row() == 0


def test_arrow_keys_switch_the_candidate(harness: Harness) -> None:
    window = open_review(harness, shop())
    panel = window.inspector
    first = panel.candidate
    assert first is not None and len(panel._candidates) > 1
    QTest.keyClick(window.table, Qt.Key.Key_Right)
    second = panel.candidate
    assert second is not None and second.asin != first.asin
    for _ in range(3):
        QTest.keyClick(window.table, Qt.Key.Key_Left)
    assert panel.candidate == first


def test_the_open_product_stays_when_the_app_settles_others(harness: Harness) -> None:
    """During a scan the engine looks through Review again and approves products by itself."""
    controller = shop()
    window = open_review(harness, controller)
    window.table.selectRow(5)
    ids = [row.listing_id for i in range(8) if (row := window.model.row_at(i)) is not None]
    wait_until(lambda: window.inspector.listing_id == ids[5])
    for listing_id in ids[:3]:
        controller.decisions[listing_id] = (Decision.APPROVED, "B0DEMO0000")
    harness.settle(window)
    assert window.inspector.listing_id == ids[5]
    assert window.table.currentIndex().row() == 2
    QTest.keyClick(window.table, Qt.Key.Key_A)
    wait_until(lambda: window.inspector.listing_id == ids[6])
    assert controller.decisions[ids[5]][0] is Decision.APPROVED


def test_the_list_goes_on_when_the_open_product_itself_was_settled(harness: Harness) -> None:
    controller = shop()
    window = open_review(harness, controller)
    window.table.selectRow(5)
    ids = [row.listing_id for i in range(8) if (row := window.model.row_at(i)) is not None]
    wait_until(lambda: window.inspector.listing_id == ids[5])
    controller.decisions[ids[5]] = (Decision.APPROVED, "B0DEMO0000")
    harness.settle(window)
    assert window.inspector.isVisible() and window.inspector.listing_id == ids[5]
    QTest.keyClick(window.table, Qt.Key.Key_R)
    wait_until(lambda: window.inspector.listing_id == ids[6])
    assert window.inspector.isVisible() and controller.decisions[ids[5]][0] is Decision.REJECTED


def test_undo_brings_the_product_back_on_screen(harness: Harness) -> None:
    controller = shop()
    window = open_review(harness, controller)
    first = window.inspector.listing_id
    QTest.keyClick(window.table, Qt.Key.Key_A)
    wait_until(lambda: window.inspector.listing_id != first)
    QTest.keyClick(window.table, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    wait_until(lambda: window.inspector.listing_id == first)
    assert controller.decisions == {}


def test_undo_without_a_panel_opens_none(harness: Harness) -> None:
    controller = shop()
    window = open_review(harness, controller)
    first = window.inspector.listing_id
    window.inspector.approve()
    wait_until(lambda: window.inspector.listing_id != first)
    window.close_inspector()
    window.export_bar.action.click()
    wait_until(lambda: controller.decisions == {})
    harness.settle(window)
    assert not window.inspector.isVisible()
