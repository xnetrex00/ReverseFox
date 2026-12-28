"""Puts the parts together and starts the desktop app."""

from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import os
import re
import sqlite3
import sys
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import IO

from . import __version__
from .config import AppConfig, data_dir, default_csv_folder, load_config
from .db import Store
from .engine import Components, Controller
from .interfaces import Matcher
from .models import Source
from .support import DATABASE

log = logging.getLogger(__name__)

#: Characters of a crash that go to the log.
_CRASH_LENGTH = 20_000
#: How each note of ``faulthandler`` begins.
_FAULT = re.compile(r"^(?=Windows fatal exception|Fatal Python error)", re.MULTILINE)
#: Stays open while the app runs, because nothing can be opened in the middle of a crash.
_crash_file: IO[str] | None = None


def create_controller(
    config: AppConfig | None = None,
    database: Path | None = None,
    csv_folder: Path | None = None,
) -> Controller:
    """The complete engine without a window. Call ``shutdown()`` when done.

    It saves the links of its queues by itself only if it gets a ``csv_folder``.
    """
    from . import providers

    config = config or load_config()
    return Controller(
        _open_store(database or data_dir() / DATABASE),
        config,
        Components(
            listing_provider=providers.create_listing_provider,
            candidate_providers=providers.create_candidate_providers,
            matcher=_create_matcher,
            provider_status=providers.provider_status,
        ),
        csv_folder,
    )


def _create_matcher(source: Source, config: AppConfig) -> Matcher:
    from .matching import create_matcher

    if source is Source.DEMO:
        from .providers.demo import DemoImageFetcher

        return create_matcher(config, DemoImageFetcher())
    return create_matcher(config)


def _open_store(path: Path) -> Store:
    """Open the database. A damaged file is set aside so that the app still starts."""
    try:
        return Store(path)
    except sqlite3.OperationalError:
        raise  # locked, read-only or disk full: the file itself is fine
    except sqlite3.DatabaseError as exc:
        aside = path.with_name(f"{path.stem}-damaged-{datetime.now():%Y%m%d-%H%M%S}.db")
        log.error("Database is damaged (%s). Moved to %s", exc, aside.name)
        os.replace(path, aside)
        for suffix in ("-wal", "-shm"):
            path.with_name(path.name + suffix).unlink(missing_ok=True)
        return Store(path)


def setup_logging() -> None:
    folder = data_dir() / "logs"
    folder.mkdir(exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        folder / "sourcefinder.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # These log the full address of every picture.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    sys.excepthook = lambda *error: log.critical("Unhandled error", exc_info=error)


def _watch_for_crashes() -> None:
    """A fault in a library ends the app at once. What Python did then goes to the log next time."""
    global _crash_file
    path = data_dir() / "logs" / "crash.txt"
    with suppress(OSError):
        if path.is_file() and (text := path.read_text("utf-8", "replace").strip()):
            # On Windows there may be faults before it that a library has got over by itself.
            notes = [note for note in _FAULT.split(text) if note]
            log.error(
                "The app did not end properly last time. The last of %d notes:\n%s",
                len(notes),
                notes[-1][:_CRASH_LENGTH],
            )
        _crash_file = path.open("w", encoding="utf-8")
        faulthandler.enable(_crash_file)


def _no_crash() -> None:
    """Empty the notes: on Windows they also name faults that a library has got over by itself.

    The watch goes on, because the end of the process can still fail.
    """
    if _crash_file is not None:
        with suppress(OSError):
            _crash_file.seek(0)
            _crash_file.truncate()


def _lock_instance() -> IO[str] | None:
    """Hold a lock while the app runs. None if another instance has it.

    Two engines on one database would both work on the same scan.
    """
    file = open(data_dir() / "sourcefinder.lock", "a", encoding="utf-8")
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        return None
    return file


def _show_error(message: str) -> None:
    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication.instance() or QApplication(sys.argv[:1])
    QMessageBox.critical(None, "SourceFinder", message)
    del app


def main() -> int:
    setup_logging()
    lock = _lock_instance()
    if lock is None:
        _show_error("SourceFinder is already running.")
        return 0
    log.info("SourceFinder %s starts", __version__)
    _watch_for_crashes()
    try:
        config = load_config()
        controller = create_controller(config, csv_folder=default_csv_folder())
    except Exception as exc:
        log.exception("Start failed")
        _show_error(f"SourceFinder could not start: {exc}")
        return 1
    try:
        from .ui.main_window import run

        return run(controller, config)
    finally:
        controller.shutdown()
        _no_crash()
        lock.close()
        log.info("SourceFinder ends")
