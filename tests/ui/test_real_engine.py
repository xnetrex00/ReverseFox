"""The window on the real engine, database, matcher and demo data. No network."""

from __future__ import annotations

import logging
import zipfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog
from ui_harness import Harness, wait_until

from sourcefinder.app import create_controller, setup_logging
from sourcefinder.config import AppConfig, QueueConfig, data_dir
from sourcefinder.interfaces import Blocked
from sourcefinder.models import (
    Candidate,
    Decision,
    ExportFormat,
    ResultQuery,
    ResultView,
    ScanState,
)
from sourcefinder.providers.demo import DemoCandidateProvider
from sourcefinder.support import DATABASE
from sourcefinder.ui.main_window import MainWindow
from sourcefinder.ui.real_services import create_services
from sourcefinder.ui.text import status_label


class BlockedSearch(DemoCandidateProvider):
    """Every search meets a CAPTCHA until ``open`` is set."""

    open = False

    async def by_identifiers(self, codes: Sequence[str]) -> list[Candidate]:
        self._check()
        return await super().by_identifiers(codes)

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]:
        self._check()
        return await super().by_keywords(query, limit)

    def _check(self) -> None:
        if not self.open:
            raise Blocked("Amazon.de", "Amazon.de is asking for a check.")


def test_block_is_shown_and_resume_goes_on(
    app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(BlockedSearch, "open", False)
    controller = create_controller(AppConfig(), database=tmp_path / "test.db")
    controller._components = replace(
        controller._components, candidate_providers=lambda _source, _config: [BlockedSearch()]
    )
    window = MainWindow(
        controller, AppConfig(), create_services(), store_config=lambda _config: None
    )
    window._confirm_close = lambda: True  # type: ignore[method-assign]
    try:
        window.show()
        window._start(["demo:40"], demo=True)
        wait_until(lambda: window.state_label.text().startswith("Waiting for you"), 20_000)
        notice = window.notices.notices["issue"]
        assert notice.text.startswith("Amazon.de is asking for a check. The next try is ")
        assert [action.value for action in notice.actions] == [
            "Open Browser Window",
            "Try Again Now",
        ]
        assert window.pause_button.text() == "Pause Scan" and window.pause_button.isEnabled()

        wait_until(lambda: window.model.rowCount() > 0, 20_000)
        left = controller.results(ResultQuery((window._scans[0].scan_id,)))
        unsearched = [row for row in left if not row.searched]
        assert unsearched and {status_label(row) for row in unsearched} == {"Not Searched"}
        assert window.tabs[ResultView.NOT_FOUND]._count == 0

        BlockedSearch.open = True
        window._act_on_notice(notice.actions[1], notice.scan_ids)
        wait_until(lambda: window.state_label.text().startswith("Scan complete"), 60_000)
        Harness.settle(window)
        assert "issue" not in window.notices.notices
        assert "unsearched" not in window.notices.notices
        assert window.figures["Products Scanned"].value() == "40"
    finally:
        window.close()
        window.deleteLater()


def test_demo_scan_from_start_to_export(
    app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path))
    controller = create_controller(AppConfig(), database=tmp_path / "test.db")
    window = MainWindow(
        controller, AppConfig(), create_services(), store_config=lambda _config: None
    )
    try:
        window.show()
        window._start(["demo:40"], demo=True)
        ended = ("Scan complete", "Scan failed")
        wait_until(lambda: window.state_label.text().startswith(ended), 60_000)
        Harness.settle(window)
        scan_id = window._scans[0].scan_id
        assert window._scans[0].progress.state is ScanState.COMPLETED
        assert window.figures["Products Scanned"].value() == "40"
        assert "demo" in window.notices.notices
        assert not window.pause_button.isEnabled() and not window.stop_button.isEnabled()

        missing = controller.results(ResultQuery((scan_id,), ResultView.NOT_FOUND))
        window.show_view(ResultView.NOT_FOUND)
        Harness.settle(window)
        window.table.selectRow(0)
        wait_until(lambda: window.inspector.isVisible())
        assert window.inspector.listing_id == missing[0].listing_id
        wait_until(lambda: not window.inspector._ebay_picture.pixmap().isNull())
        window.inspector.finder.take("https://www.amazon.de/x/dp/B0ABCDEFGH?tag=a")
        wait_until(lambda: "Added" in window.export_bar.message.text())
        added = controller.results(ResultQuery((scan_id,), ResultView.LINKS))
        assert any(r.asin == "B0ABCDEFGH" and r.decision is Decision.APPROVED for r in added)

        target = tmp_path / "links.csv"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(target), ""))
        window.export(ExportFormat.CSV)
        wait_until(lambda: "saved to links.csv" in window.export_bar.message.text())
        lines = target.read_text("utf-8").splitlines()
        assert "https://www.amazon.de/dp/B0ABCDEFGH" in lines
        assert lines == controller.links((scan_id,)) and len(lines) == len(set(lines))
    finally:
        window.close()
        window.deleteLater()


def test_approve_all_and_undo(
    app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path))
    controller = create_controller(AppConfig(), database=tmp_path / "test.db")
    window = MainWindow(
        controller, AppConfig(), create_services(), store_config=lambda _config: None
    )
    asked: list[tuple[Decision, int]] = []
    answer = [False, True]

    def confirm(decision: Decision, count: int) -> bool:
        asked.append((decision, count))
        return answer.pop(0)

    window._confirm_all = confirm  # type: ignore[method-assign]
    try:
        window.show()
        window._start(["demo:100"], demo=True)
        wait_until(lambda: window.state_label.text().startswith("Scan complete"), 60_000)
        Harness.settle(window)
        assert not window.approve_all_button.isVisible()
        scan_id = window._scans[0].scan_id
        links, review = len(controller.links([scan_id])), window.tabs[ResultView.REVIEW]._count
        assert review > 0
        window.show_view(ResultView.REVIEW)
        wait_until(lambda: window.approve_all_button.isVisible())
        assert not window.undo_all_button.isVisible()

        window.approve_all_button.click()
        wait_until(lambda: len(asked) == 1)
        Harness.settle(window)
        assert len(controller.links([scan_id])) == links  # Cancel changes nothing
        window.approve_all_button.click()
        wait_until(lambda: window.tabs[ResultView.REVIEW]._count == 0)
        assert asked == [(Decision.APPROVED, review)] * 2
        assert len(controller.links([scan_id])) > links
        wait_until(lambda: window.undo_all_button.isVisible())
        assert not window.approve_all_button.isVisible()

        window.undo_all_button.click()
        wait_until(lambda: window.tabs[ResultView.REVIEW]._count == review)
        assert len(controller.links([scan_id])) == links
    finally:
        window.close()
        window.deleteLater()


def test_the_log_is_saved_as_one_file(
    app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path / "Käufer"))
    opened: list[str] = []
    monkeypatch.setattr(
        "sourcefinder.ui.main_window.QDesktopServices.openUrl",
        lambda url: opened.append(url.toLocalFile()),
    )
    config = AppConfig(queue=QueueConfig(folder="C:/Users/Somebody"))
    setup_logging()
    controller = create_controller(config, database=data_dir() / DATABASE)
    window = MainWindow(controller, config, create_services(), store_config=lambda _config: None)
    try:
        window.show()
        window._start(["demo:30"], demo=True)
        wait_until(lambda: window.state_label.text().startswith("Scan complete"), 60_000)
        window.log_action.trigger()
        wait_until(lambda: bool(opened))
        [path] = Path(opened[0]).glob("*.zip")
        with zipfile.ZipFile(path) as archive:
            assert archive.namelist() == [
                "summary.txt",
                "products.csv",
                "sourcefinder.log",
            ]
            summary = archive.read("summary.txt").decode()
            log = archive.read("sourcefinder.log").decode()
        assert "30 products" in summary and "exact, decision none: " in summary
        assert "requests to " in summary and "Somebody" not in summary
        assert "Scan 1: running, 0 of" in log
    finally:
        window.close()
        window.deleteLater()
        logging.basicConfig(handlers=[logging.NullHandler()], force=True)
