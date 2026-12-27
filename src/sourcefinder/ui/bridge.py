"""Runs controller calls off the interface thread and brings their results back as Qt signals."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal, Slot

log = logging.getLogger(__name__)

Callback = Callable[[Any], None]


class Bridge(QObject):
    """Separate workers for commands, queries and slow jobs, so nothing holds up Pause or Stop.

    Commands run in the order they were given. Results arrive in the interface thread.
    """

    #: ScanProgress of the running scan. Time left and waiting times are only in here, the
    #: stored progress does not have them.
    changed = Signal(object)
    failed = Signal(object)  # an exception that the caller did not ask to handle
    _finished = Signal(object, object)

    def __init__(self, controller: Any, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._commands = ThreadPoolExecutor(1, thread_name_prefix="ui-command")
        self._queries = ThreadPoolExecutor(1, thread_name_prefix="ui-query")
        self._slow = ThreadPoolExecutor(1, thread_name_prefix="ui-slow")
        self._closed = False
        self._finished.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        self._unsubscribe = controller.subscribe(self._on_progress)

    def _on_progress(self, progress: Any) -> None:  # engine thread
        if not self._closed:
            self.changed.emit(progress)

    def query(
        self, work: Callable[[], Any], done: Callback, failed: Callback | None = None
    ) -> None:
        self._submit(self._queries, work, done, failed)

    def command(
        self, work: Callable[[], Any], done: Callback | None = None, failed: Callback | None = None
    ) -> None:
        self._submit(self._commands, work, done, failed)

    def slow(self, work: Callable[[], Any], done: Callback, failed: Callback | None = None) -> None:
        """For network checks and large exports."""
        self._submit(self._slow, work, done, failed)

    def _submit(
        self,
        pool: ThreadPoolExecutor,
        work: Callable[[], Any],
        done: Callback | None,
        failed: Callback | None,
    ) -> None:
        if self._closed:
            return

        def run() -> None:
            outcome: Callback | None
            try:
                value = work()
            except Exception as error:  # every failure must reach the interface, whatever its type
                if failed is None:
                    log.exception("Controller call failed")
                else:
                    log.info("Controller call failed: %s", type(error).__name__)
                outcome, value = failed or self.failed.emit, error
            else:
                outcome = done
            if not self._closed:
                self._finished.emit(outcome, value)

        pool.submit(run)

    @Slot(object, object)
    def _deliver(self, callback: Callback | None, value: Any) -> None:
        if callback is not None and not self._closed:
            callback(value)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if callable(self._unsubscribe):
            self._unsubscribe()
        self._commands.shutdown(wait=True)
        self._queries.shutdown(wait=True, cancel_futures=True)
        self._slow.shutdown(wait=False, cancel_futures=True)
