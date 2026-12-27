"""The window on the real engine, database, matcher and demo data. No network."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog
from ui_harness import Harness, wait_until

from sourcefinder.app import create_controller
from sourcefinder.config import AppConfig
from sourcefinder.models import Decision, ExportFormat, ResultQuery, ResultView, ScanState
from sourcefinder.ui.main_window import MainWindow
from sourcefinder.ui.real_services import create_services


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
