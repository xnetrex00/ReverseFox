"""Garbage of the engine's threads must not take window objects apart there."""

from __future__ import annotations

import threading

from PySide6.QtWidgets import QApplication
from ui_harness import wait_until

FREED_IN: list[int] = []


class Loop:
    """Only the garbage collection can free it."""

    def __init__(self) -> None:
        self.itself = self

    def __del__(self) -> None:
        FREED_IN.append(threading.get_ident())


def test_garbage_of_a_worker_is_collected_in_the_interface_thread(app: QApplication) -> None:
    def work() -> None:
        for _ in range(20_000):
            Loop()

    worker = threading.Thread(target=work)
    worker.start()
    wait_until(lambda: len(FREED_IN) > 19_000)
    worker.join()
    assert set(FREED_IN) == {threading.get_ident()}
