"""Keeps Windows from falling asleep by itself while a scan runs. The screen may turn off."""

from __future__ import annotations

import logging
import sys

log = logging.getLogger(__name__)

_CONTINUOUS = 0x80000000
_SYSTEM_REQUIRED = 0x00000001


class Awake:
    """Windows ties the request to the calling thread, so use an object from one thread only.

    It ends by itself with that thread. Closing the lid and "Sleep" in the start menu still work,
    and a laptop on battery may sleep anyway.
    """

    def __init__(self) -> None:
        self._on = False

    def keep(self, on: bool) -> None:
        if on != self._on:
            self._on = on
            _request(_CONTINUOUS | (_SYSTEM_REQUIRED if on else 0))


def _request(flags: int) -> None:
    if sys.platform == "win32":
        import ctypes

        if not ctypes.WinDLL("kernel32").SetThreadExecutionState(ctypes.c_uint(flags)):
            log.warning("Windows did not accept the request to stay awake")
