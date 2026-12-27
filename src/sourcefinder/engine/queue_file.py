"""The CSV file that a queue writes by itself, and the report on how the queue went."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from ..config import AppConfig
from ..db.store import Store
from ..export import write_links
from ..models import QueueReport

log = logging.getLogger(__name__)


class QueueFile:
    """One file per queue. It is replaced as a whole each time, so it is complete at any moment.

    Blocking, so call it in a worker thread, one call at a time. Results of demo scans are never
    saved.
    """

    def __init__(self, store: Store, queue_id: int, folder: Path | None) -> None:
        """``folder`` is used unless the settings name another one. None: never save."""
        self._store, self._folder = store, folder
        self._path: Path | None = None
        self._saved: list[str] = []
        self.report = QueueReport(queue_id)
        self.refresh()

    def refresh(self) -> None:
        """Take in scans that have joined or left the queue."""
        ids = sorted(s.id for s in self._store.scans() if s.queue_id == self.report.queue_id)
        self.report = replace(self.report, scan_ids=tuple(ids))

    def save(self, config: AppConfig, *, final: bool = False) -> None:
        """Bring the file up to date. ``final`` is for the end of the queue.

        Only then the links count as exported, and a file that is open in another program gets
        a neighbour with a number. Before that, such a file is left for the next time.
        """
        self.refresh()
        if self._folder is None or not config.queue.save_csv:
            return
        scans = [s for s in self._store.scans() if s.id in self.report.scan_ids and not s.demo]
        scan_ids = [s.id for s in scans]
        asins = self._store.link_asins(scan_ids, only_new=config.export_new_only)
        if not asins:
            return
        if asins != self._saved or not self._path or not self._path.exists():
            if self._path is None:
                folder = Path(config.queue.folder) if config.queue.folder else self._folder
                started = min(s.created_at for s in scans).astimezone()
                self._path = folder / f"amazon-links-{started:%Y-%m-%d_%H-%M-%S}.csv"
            try:
                self._path = self._write(self._path, asins, config.export_header, final)
            except OSError as exc:
                log.warning("Saving %s failed: %s", self._path, exc)
                reason = f"{self._path.parent} cannot be written to: {exc.strerror or exc}"
                self.report = replace(self.report, error=reason)
                return
            self._saved = asins
            self.report = replace(self.report, path=str(self._path), links=len(asins), error="")
        if final:
            self._store.mark_exported(asins, scan_ids)

    @staticmethod
    def _write(path: Path, asins: list[str], header: bool, final: bool) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        problem: OSError | None = None
        for target in _names(path) if final else [path]:
            try:
                write_links(target, asins, header=header)
            except PermissionError as exc:  # open in Excel, for example
                problem = problem or exc
            else:
                return target
        assert problem is not None
        raise problem

    def finish(self) -> None:
        self.report = replace(self.report, finished_at=datetime.now(UTC))


def _names(path: Path) -> Iterator[Path]:
    yield path
    for number in range(2, 10):
        yield path.with_stem(f"{path.stem}-{number}")
