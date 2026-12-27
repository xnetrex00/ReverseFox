# ruff: noqa: E501
"""Short Amazon search queries made from an eBay listing.

Searches are the scarce resource, so the first query has to work on its own: it names brand, model and product
type, and also size, capacity, colour and pack count, because those decide which variant the search returns.
"""

from __future__ import annotations

import re

from ..models import Listing
from . import vocab
from .brands import BRANDS
from .codes import is_distinctive, normalize_brand
from .text import UNIT_WORDS, canonical_token, fold

_MAX_WORDS = 10
_BROAD_WORDS = 5
_WORD = re.compile(r"(?:[^\s,;|()\[\]{}!?*~\"“”„]|(?<=\d),(?=\d))+")
_EDGE = re.compile(r"^[^\w]+|[^\w+²³°%]+$")
_COUNTED = UNIT_WORDS | {"stueck", "stk", "paar", "teilig", "pack", "er"}
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def build_queries(listing: Listing) -> list[str]:
    """Best first: everything that identifies the variant, then the part number alone, then a broader query."""
    words = _clean(listing.title)
    brand = " ".join(str(listing.brand).split()) if normalize_brand(listing.brand) else ""
    if brand and fold(brand) not in fold(" ".join(words)):
        words = [*brand.split(), *words]
    part = _part_number(listing)
    if part and fold(part) not in fold(" ".join(words)):
        words.append(part)

    chosen = _most_telling(words, _MAX_WORDS)
    queries = [" ".join(chosen)]
    if part and brand:
        queries.append(f"{brand} {part}")
    broad = _most_telling(
        [w for w in chosen if _importance(w, 0) > 1 and not _is_detail(w)], _BROAD_WORDS
    )
    if len(broad) >= 2:
        queries.append(" ".join(broad))
    return [q for q in dict.fromkeys(queries) if q]


def _part_number(listing: Listing) -> str | None:
    for value in (listing.mpn, listing.model):
        text = " ".join(str(value or "").split())
        if len(text) <= 25 and is_distinctive(re.sub(r"[^0-9A-Za-z]", "", text).upper()):
            return text
    return None


def _clean(title: str) -> list[str]:
    """Title words in their original spelling, without sales phrases, emojis and repeated meanings."""
    words: list[str] = []
    seen: set[str] = set()
    for raw in _WORD.findall(title.replace("+", " + ")):
        word = _EDGE.sub("", raw)
        key = fold(word)
        if not re.search(r"\w", key) or key in vocab.MARKETING:
            continue
        if key in vocab.STOPWORDS and key not in vocab.COMPAT_MARKERS:
            continue
        if key in _COUNTED and words and _NUMBER.fullmatch(words[-1]):
            words[-1] += word if key in {"%", '"'} else f" {word}"  # keep "140 cm" together
            continue
        meaning = canonical_token(key)
        if meaning in seen and not key.isdigit():
            continue
        seen.add(meaning)
        words.append(word)
    while words and fold(words[-1]) in vocab.COMPAT_MARKERS | vocab.STOPWORDS:
        words.pop()
    return words


def _importance(word: str, position: int) -> float:
    key = fold(word)
    if key in vocab.GENERIC or key in vocab.BUNDLE_MARKERS or key.endswith("%"):
        return 1
    if any(c.isdigit() for c in key) or key in vocab.EDITIONS or key in BRANDS:
        return 5
    if key in vocab.COLORS or key in vocab.COMPAT_MARKERS or len(key) <= 2:
        return 4
    return 4.5 - min(position, 15) * 0.2  # sellers put the important words first


def _most_telling(words: list[str], limit: int) -> list[str]:
    ranked = sorted(range(len(words)), key=lambda i: (-_importance(words[i], i), i))[:limit]
    return [words[i] for i in sorted(ranked)]


def _is_detail(word: str) -> bool:
    key = fold(word)
    measure = re.fullmatch(r"[\d.,x ]+(?:x|mm|cm|m|g|kg|ml|l|w|v|mah|ah|gb|tb|er|stk|stueck)?", key)
    return bool(measure) or key in vocab.COLORS or key in vocab.COMPAT_MARKERS
