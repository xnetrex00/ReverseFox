"""Small text helpers shared by the data sources."""

from __future__ import annotations

import re

_PRICE = re.compile(r"\d{1,3}(?:[.\s]\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?")


def squeeze(text: str | None) -> str:
    """Single spaces, no surrounding ones."""
    return " ".join((text or "").split())


def parse_price(text: str | None) -> float | None:
    """The first amount in a German or plain price, for example "EUR 1.234,50" or "12.99"."""
    found = _PRICE.search(text or "")
    if not found:
        return None
    amount = re.sub(r"\s", "", found[0])
    if "," in amount:
        amount = amount.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", amount):
        amount = amount.replace(".", "")
    return float(amount)


def parse_count(text: str) -> int | None:
    """A whole number with German or English thousands separators."""
    digits = re.sub(r"[.,\s]", "", text)
    return int(digits) if digits.isdigit() else None
