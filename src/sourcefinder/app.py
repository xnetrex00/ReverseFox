"""Puts the parts together and starts the desktop app."""

from __future__ import annotations

import logging
import logging.handlers
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import IO

from .config import AppConfig, data_dir, load_config
from .credentials import CredentialStore
from .db import Store
from .engine import Components, Controller
from .interfaces import Matcher
from .models import Source

log = logging.getLogger(__name__)

DATABASE = "sourcefinder.db"


def create_controller(
    config: AppConfig | None = None,
    credentials: CredentialStore | None = None,
    database: Path | None = None,
) -> Controller:
    """The complete engine without a window. Call ``shutdown()`` when done."""
    from . import providers

    config = config or load_config()
    secrets = credentials or CredentialStore()
    return Controller(
        _open_store(database or data_dir() / DATABASE),
        config,
        Components(
            listing_provider=lambda source, cfg: providers.create_listing_provider(
                source, cfg, secrets
            ),
            candidate_providers=lambda source, cfg: providers.create_candidate_providers(
                source, cfg, secrets
            ),
            matcher=_create_matcher,
            provider_status=lambda cfg: providers.provider_status(cfg, secrets),
        ),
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
    # These log full request addresses, which can contain keys and what is being searched for.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    sys.excepthook = lambda *error: log.critical("Unhandled error", exc_info=error)


def _lock_instance() -> IO[str] | None:
    """Hold a lock while the app runs. None if another instance has it.

    Two engines on one database would both work on the same scan.
    """
    file = open(data_dir() / "sourcefinder.lock", "w", encoding="utf-8")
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
    try:
        config, credentials = load_config(), CredentialStore()
        controller = create_controller(config, credentials)
    except Exception as exc:
        log.exception("Start failed")
        _show_error(f"SourceFinder could not start: {exc}")
        return 1
    try:
        from .ui.main_window import run

        return run(controller, config, credentials)
    finally:
        controller.shutdown()
        lock.close()
