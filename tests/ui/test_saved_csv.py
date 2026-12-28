"""The CSV that the app saves by itself gets the decisions that are made after the scan."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fake_controller import FakeController
from ui_harness import Harness, pause, wait_until

from sourcefinder.models import QueueReport, ResultView, ScanState
from sourcefinder.ui import saved_csv
from sourcefinder.ui.main_window import MainWindow
from sourcefinder.ui.saved_csv import SavedFile


@pytest.fixture(autouse=True)
def without_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(saved_csv, "_DELAY_MS", 20)


def finished(folder: Path) -> tuple[FakeController, Path]:
    controller = FakeController(rate=0)
    scan = controller.add("shop", 200)
    path = folder / "amazon-links.csv"
    path.write_text("https://www.amazon.de/dp/B0OLD00000\n")
    controller.report = QueueReport(1, (scan,), str(path), 1, "", datetime.now(UTC))
    return controller, path


def approve_one(window: MainWindow) -> None:
    window.tabs[ResultView.REVIEW].click()
    wait_until(lambda: window.inspector.isVisible())
    shown = window.inspector.listing_id
    window.inspector.approve()
    wait_until(lambda: window.inspector.listing_id != shown)


def lines(path: Path) -> int:
    return len(path.read_text().splitlines())


def test_an_approval_gets_into_the_saved_file(harness: Harness, tmp_path: Path) -> None:
    controller, path = finished(tmp_path)
    window = harness.open(controller)
    assert lines(path) == 1  # nothing is written unless something was decided
    approve_one(window)
    wait_until(lambda: lines(path) == window.export_bar.links > 1)

    def told() -> bool:
        texts = [n.text for key, n in window.notices.notices.items() if key.startswith("queue")]
        return f" {lines(path)} new links saved in amazon-links.csv" in texts[0]

    wait_until(told)
    harness.settle(window)  # the engine still reports the old number
    assert told()


def test_so_does_one_on_the_next_day(harness: Harness, tmp_path: Path) -> None:
    controller, path = finished(tmp_path)
    harness.open(controller).close()
    controller.report = None  # the engine knows only the queues since its start
    window = harness.open(controller)
    approve_one(window)
    wait_until(lambda: lines(path) == window.export_bar.links > 1)


def test_and_one_right_before_closing(
    harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(saved_csv, "_DELAY_MS", 60_000)
    controller, path = finished(tmp_path)
    window = harness.open(controller)
    approve_one(window)
    assert lines(path) == 1
    window.close()
    assert lines(path) > 1


def test_a_file_that_was_deleted_stays_away(harness: Harness, tmp_path: Path) -> None:
    controller, path = finished(tmp_path)
    window = harness.open(controller)
    path.unlink()
    approve_one(window)
    pause(200)
    assert not path.exists() and window.export_bar.message.text().startswith("Approved")


def test_a_file_open_in_another_program_is_reported(
    harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _path = finished(tmp_path)

    def locked(*_args: object, **_options: object) -> None:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(controller, "export", locked)
    window = harness.open(controller)
    approve_one(window)
    wait_until(lambda: "open in another program" in window.export_bar.message.text())
    assert "amazon-links.csv lacks your latest decisions" in window.export_bar.message.text()


def test_while_the_queue_runs_the_file_is_the_engine_s(harness: Harness, tmp_path: Path) -> None:
    controller, path = finished(tmp_path)
    controller.report = QueueReport(1, (1,), str(path), 1)
    controller.set(1, state=ScanState.PAUSED)
    window = harness.open(controller)
    window.show_results()
    approve_one(window)
    pause(200)
    assert lines(path) == 1


def test_what_is_remembered_survives_nonsense() -> None:
    file = SavedFile("C:\\Users\\Ü\\links.csv", (3, 4))
    assert SavedFile.from_text(file.to_text()) == file
    for text in ("", "{", "7", "[]", '["x", "y"]'):
        assert SavedFile.from_text(text) is None
