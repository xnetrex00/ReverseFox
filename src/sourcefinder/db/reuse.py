"""What a scan takes over from earlier scans of the same listings."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import Enum, auto

from ..config import MatchingConfig
from ..models import Decision, MatchStatus, Source

#: Settings that change the speed, not the result.
_SPEED_ONLY = ("device", "image_batch_size")


def rules_of(version: str, config: MatchingConfig) -> str:
    """How the matcher decides: its version and the settings that change its decisions."""
    settings = {k: v for k, v in asdict(config).items() if k not in _SPEED_ONLY}
    return " ".join([version, *(f"{k}={v}" for k, v in settings.items())])


class Step(Enum):
    """What an unchanged listing still needs."""

    #: Nothing: the earlier result stands.
    TAKE_OVER = auto()
    #: Another decision with the details and answers that are already here.
    DECIDE_AGAIN = auto()
    #: Another search, because the last one found nothing and is long ago. Less urgent than new
    #: listings.
    SEARCH_AGAIN = auto()
    #: The search that it never got.
    SEARCH = auto()


@dataclass(frozen=True, slots=True)
class Reuse:
    """The conditions under which earlier results count for a scan."""

    source: Source
    #: See ``rules_of``.
    rules: str
    #: What is asked: search mode and providers. "Not found" says something only about these.
    search: str
    #: "Not found" counts if the search took place after this time. Matches do not age: whether
    #: the product can still be bought is not this app's business.
    no_match_after: float

    @property
    def version(self) -> str:
        return f"{self.rules}|{self.search}"

    def choose(self, earlier: Sequence[sqlite3.Row]) -> tuple[sqlite3.Row, Step]:
        """The result to build on, from those of one unchanged listing, newest first."""
        newest = earlier[0]
        if newest["decision"] == Decision.APPROVED:
            return newest, Step.TAKE_OVER
        settled = [
            r
            for r in earlier
            if r["status"] == MatchStatus.EXACT
            or (r["searched"] and r["status"] != MatchStatus.ERROR)
        ]
        for r in settled:
            same_search = r["matcher_version"] == self.version
            # A verified match is one whatever search led to it.
            verified = r["status"] == MatchStatus.EXACT and r["matcher_version"].startswith(
                f"{self.rules}|"
            )
            if same_search or verified:
                return r, Step.SEARCH_AGAIN if self._too_old(r) else Step.TAKE_OVER
        if settled:
            r = settled[0]
            return r, Step.SEARCH_AGAIN if self._too_old(r) else Step.DECIDE_AGAIN
        return newest, Step.SEARCH

    def _too_old(self, r: sqlite3.Row) -> bool:
        return bool(r["status"] == MatchStatus.NOT_FOUND and r["matched_at"] <= self.no_match_after)
