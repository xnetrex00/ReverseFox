"""Starting the app when something is in the way."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from sourcefinder import app
from sourcefinder.db import Store


@pytest.fixture(autouse=True)
def own_data_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path))


def damage(path: Path, offset: int) -> None:
    with open(path, "r+b") as file:
        file.seek(offset)
        file.write(b"damaged!" * 500)


def test_a_file_that_is_no_database_is_set_aside(tmp_path: Path) -> None:
    path = tmp_path / app.DATABASE
    path.write_bytes(b"this is not a database " * 1000)

    store = app._open_store(path)
    assert store.scans() == []
    store.close()

    (aside,) = tmp_path.glob("sourcefinder-damaged-*.db")
    assert aside.read_bytes().startswith(b"this is not a database")


def test_a_damaged_database_is_set_aside(tmp_path: Path) -> None:
    path = tmp_path / app.DATABASE
    Store(path).close()
    damage(path, 0)

    store = app._open_store(path)
    assert store.scans() == []
    store.close()
    assert len(list(tmp_path.glob("sourcefinder-damaged-*.db"))) == 1


def test_a_locked_database_is_left_where_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(_: Path) -> Store:
        raise sqlite3.OperationalError("database is locked")

    path = tmp_path / app.DATABASE
    path.write_bytes(b"precious")
    monkeypatch.setattr(app, "Store", locked)
    with pytest.raises(sqlite3.OperationalError):
        app._open_store(path)
    assert path.read_bytes() == b"precious"


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
@pytest.mark.parametrize("content", [b"not a database " * 1000, b""])
def test_a_failed_start_closes_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes
) -> None:
    """Otherwise Windows refuses to move the damaged file."""

    def refuse(_: sqlite3.Connection) -> None:
        raise sqlite3.DatabaseError("malformed")

    monkeypatch.setattr("sourcefinder.db.store.migrate", refuse)
    path = tmp_path / "broken.db"
    path.write_bytes(content)
    with pytest.raises(sqlite3.DatabaseError) as caught:
        Store(path)
    still_open = [file.resolve() for file in Path("/proc/self/fd").iterdir()]
    assert path.resolve() not in still_open
    del caught


def test_only_one_instance_runs() -> None:
    first = app._lock_instance()
    assert first is not None
    assert app._lock_instance() is None
    first.close()
    again = app._lock_instance()
    assert again is not None
    again.close()


def test_a_second_instance_says_so_and_leaves(monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[str] = []
    monkeypatch.setattr(app, "_show_error", messages.append)
    monkeypatch.setattr(app, "setup_logging", lambda: None)
    first = app._lock_instance()
    assert first is not None
    assert app.main() == 0
    assert messages == ["SourceFinder is already running."]
    first.close()


def test_a_failed_start_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_: object, **options: object) -> None:
        raise RuntimeError("no luck")

    messages: list[str] = []
    monkeypatch.setattr(app, "_show_error", messages.append)
    monkeypatch.setattr(app, "setup_logging", lambda: None)
    monkeypatch.setattr(app, "create_controller", broken)
    assert app.main() == 1
    assert messages == ["SourceFinder could not start: no luck"]


def test_a_crash_is_in_the_log_after_the_next_start(tmp_path: Path) -> None:
    script = "from sourcefinder import app; app.setup_logging(); app._watch_for_crashes(); "
    crash = "import faulthandler; faulthandler._sigsegv()"
    ended = subprocess.run([sys.executable, "-c", script + crash], timeout=60)
    assert ended.returncode != 0
    log = tmp_path / "logs" / "sourcefinder.log"
    assert "fault" not in log.read_text("utf-8")

    for _ in range(2):
        subprocess.run([sys.executable, "-c", script], timeout=60, check=True)
    text = log.read_text("utf-8")
    assert text.count("The app did not end properly last time") == 1
    assert "<module>" in text


def test_the_last_of_several_faults_is_the_crash(tmp_path: Path) -> None:
    fault = "Windows fatal exception: code 0x8001010d\n\nThread 1:\n  harmless\n"
    crash = "Windows fatal exception: access violation\n\nThread 2:\n  the culprit\n"
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "crash.txt").write_text(fault * 2 + crash, "utf-8")
    script = "from sourcefinder import app; app.setup_logging(); app._watch_for_crashes()"
    subprocess.run([sys.executable, "-c", script], timeout=60, check=True)
    text = (tmp_path / "logs" / "sourcefinder.log").read_text("utf-8")
    assert "The last of 3 notes:\nWindows fatal exception: access violation" in text
    assert "the culprit" in text and "harmless" not in text


def test_a_fault_that_a_library_got_over_is_no_crash(tmp_path: Path) -> None:
    script = "from sourcefinder import app; app.setup_logging(); app._watch_for_crashes(); "
    fault = "import faulthandler; faulthandler.dump_traceback(app._crash_file); app._no_crash()"
    subprocess.run([sys.executable, "-c", script + fault], timeout=60, check=True)
    assert (tmp_path / "logs" / "crash.txt").read_bytes() == b""
    subprocess.run([sys.executable, "-c", script + fault], timeout=60, check=True)
    assert "did not end properly" not in (tmp_path / "logs" / "sourcefinder.log").read_text("utf-8")
