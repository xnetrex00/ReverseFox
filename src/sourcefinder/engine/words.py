"""Comparing titles word by word, to tell which products are worth a closer look."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

_WORD = re.compile(r"[^\W_]+")
#: Sellers and Amazon rarely agree on every word.
_ENOUGH = 0.8
_LEAST_WORDS = 3


def words_of(text: str) -> list[str]:
    """Lower case, without accents, as the full-text search of the database has them."""
    plain = unicodedata.normalize("NFKD", text.casefold())
    return _WORD.findall("".join(c for c in plain if not unicodedata.combining(c)))


def covers(title: str, words: Sequence[str]) -> bool:
    """Whether ``title`` has nearly all of the ``words``, and every one with a digit."""
    if len(words) < _LEAST_WORDS:
        return False
    there = set(words_of(title))
    # German joins words: "Schreibtisch Lampe" and "Schreibtischlampe".
    joined = "".join(words_of(title))
    missing = [w for w in words if w not in there and (len(w) < 4 or w not in joined)]
    if any(any(c.isdigit() for c in w) for w in missing):
        return False
    return len(missing) <= (1 - _ENOUGH) * len(words)
