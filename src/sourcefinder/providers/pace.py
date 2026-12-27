"""How fast a site is asked for pages: faster while it answers, slower at the first trouble."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger(__name__)

SLOWEST = 60.0
_FASTER = 0.98
#: After a block the pace stays the same for this many pages.
_SETTLE = 100
#: After an error page or the like, which often comes before a block, for this many.
_SETTLE_SOON = 20
#: A pace that led to a block is approached again, but only over hundreds of pages.
_FORGET = 0.999
#: What a site did not tolerate last week says little about today.
_KEEP = 3 * 86_400.0


class Pace:
    """``seconds`` from the start of one page to the start of the next."""

    def __init__(self, shortest: float, first: float) -> None:
        self.shortest = shortest
        self.seconds = max(shortest, first)
        #: The pace does not get faster than this. A block raises it.
        self.limit = shortest
        self._settle = 0

    def went_well(self) -> None:
        if self._settle:
            self._settle -= 1
            return
        self.limit = max(self.shortest, self.limit * _FORGET)
        self.seconds = max(self.limit, self.seconds * _FASTER)

    def strained(self) -> None:
        """A first sign of trouble: slower for a while, before the site blocks."""
        slower = min(self.seconds * 1.5, self.limit * 3)
        self.limit = min(SLOWEST, self.limit * 1.1)
        self.seconds = min(SLOWEST, max(self.seconds, self.limit, slower))
        self._settle = max(self._settle, _SETTLE_SOON)

    def refused(self) -> None:
        self.limit = min(SLOWEST, max(self.shortest, self.seconds * 1.5))
        self.seconds = min(SLOWEST, self.limit * 2)
        self._settle = _SETTLE


class PaceFile:
    """Keeps what led to a block, so that the next start of the app does not try it again."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def restore(self, site: str, pace: Pace) -> None:
        try:
            limit, saved = json.loads(self._path.read_text("utf-8"))[site]
            if 0 <= time.time() - saved < _KEEP:
                pace.limit = min(SLOWEST, max(pace.shortest, float(limit)))
                pace.seconds = max(pace.seconds, pace.limit)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.debug("No stored pace for %s: %r", site, exc)

    def save(self, paces: dict[str, Pace]) -> None:
        try:
            known = json.loads(self._path.read_text("utf-8"))
        except (OSError, ValueError):
            known = {}
        if not isinstance(known, dict):
            known = {}
        known |= {
            site: (round(pace.limit, 2), time.time())
            for site, pace in paces.items()
            if pace.limit > pace.shortest or site in known
        }
        if not known:
            return
        try:
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(known), "utf-8")
            os.replace(tmp, self._path)
        except OSError as exc:
            log.warning("The pace was not saved: %s", exc)
