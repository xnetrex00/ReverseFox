"""ASINs, Amazon URLs and GTINs: the one place that validates and normalizes them."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

_ASIN = re.compile(r"B[0-9A-Z]{9}")
_ISBN10 = re.compile(r"[0-9]{9}[0-9X]")
_HOSTS = {"amazon.de", "www.amazon.de", "m.amazon.de", "smile.amazon.de"}
#: The segment right before the ASIN in every known Amazon product path.
_ASIN_PATH = re.compile(
    r"/(?:dp|gp/product|gp/aw/d|gp/offer-listing|exec/obidos/asin|exec/obidos/tg/detail/-|o/asin)"
    r"(?:/product)?/([0-9A-Za-z]{10})(?=[/?#]|$)",
    re.IGNORECASE,
)


def normalize_asin(text: str | None) -> str | None:
    """Return the ASIN in upper case, or None if it cannot be one.

    ASINs start with B, except for books, whose ASIN is the ISBN-10.
    """
    asin = (text or "").strip().upper()
    if _ASIN.fullmatch(asin):
        return asin
    if _ISBN10.fullmatch(asin):
        digits = [10 if c == "X" else int(c) for c in asin]
        if sum((10 - i) * d for i, d in enumerate(digits)) % 11 == 0:
            return asin
    return None


def asin_from_url(url: str | None) -> str | None:
    """Extract the ASIN from an Amazon.de product URL. Never guesses."""
    text = (url or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or host not in _HOSTS:
        return None
    found = _ASIN_PATH.search(unquote(parts.path))
    return normalize_asin(found.group(1)) if found else None


def amazon_url(asin: str) -> str:
    """The canonical product URL. ValueError if ``asin`` is not a valid ASIN."""
    valid = normalize_asin(asin)
    if valid is None:
        raise ValueError(f"Not an ASIN: {asin!r}")
    return f"https://www.amazon.de/dp/{valid}"


def normalize_gtin(text: str | None) -> str | None:
    """Return a valid EAN-8, UPC-A, EAN-13 or GTIN-14 as 14 digits, else None.

    Checks length and check digit, and refuses codes that shops make up themselves:
    in-store numbers (prefix 02, 04, 2), coupons (05, 98, 99) and all-zero codes.
    """
    code = re.sub(r"[\s\-]", "", text or "")
    if not code.isascii() or not code.isdigit() or len(code) not in (8, 12, 13, 14):
        return None
    padded = code.zfill(14)
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(padded[:13]))
    if (10 - total % 10) % 10 != int(padded[13]):
        return None
    if not padded.strip("0"):
        return None
    if len(code) == 8:
        return None if code[0] in "02" else padded
    ean = padded[1:]
    if ean[0] == "2" or ean[:2] in ("02", "04", "05", "98", "99"):
        return None
    return padded
