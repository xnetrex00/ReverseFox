# ruff: noqa: E501
"""Which identifiers can be trusted, and how to compare part numbers and brands."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from ..identifiers import normalize_gtin

# Values sellers type into identifier fields when there is no identifier.
_PLACEHOLDERS = {
    "",
    "-",
    "--",
    "/",
    "0",
    "1",
    "n/a",
    "na",
    "n.a.",
    "none",
    "null",
    "nil",
    "unknown",
    "unbekannt",
    "nicht zutreffend",
    "nicht zutreffend.",
    "trifft nicht zu",
    "does not apply",
    "not applicable",
    "doesnotapply",
    "keine",
    "keiner",
    "kein",
    "keine angabe",
    "keine angaben",
    "k.a.",
    "k. a.",
    "ka",
    "ohne",
    "siehe beschreibung",
    "siehe artikelbeschreibung",
    "see description",
    "not specified",
    "nicht angegeben",
    "nicht vorhanden",
    "nicht verfügbar",
    "not available",
    "various",
    "diverse",
    "verschiedene",
    "other",
    "andere",
    "sonstige",
    "standard",
    "custom",
    "generic",
}
_UNBRANDED = {
    "markenlos",
    "ohne markenzeichen",
    "ohne marke",
    "no name",
    "noname",
    "no-name",
    "unbranded",
    "unbranded/generic",
    "generic",
    "generisch",
    "eigenmarke",
    "nobrand",
    "no brand",
    "neutral",
    "does not apply",
    "nicht zutreffend",
    "handmade",
    "handgefertigt",
    "oem",
    "unbekannt",
    "unknown",
}
_COMPANY_SUFFIX = re.compile(
    r"\b(gmbh|co|kg|ag|se|ltd|limited|inc|llc|corp|corporation|company|s\.?a|s\.?r\.?l|b\.?v|"
    r"deutschland|germany|europe|electronics|official|original|store|shop|marke|brand)\b\.?",
    re.IGNORECASE,
)
_DUMMY_GTINS = {
    code.zfill(14)
    for code in ("1234567890128", "0123456789012", "123456789012", "12345670", "4012345678901")
}
_DIGITS = re.compile(r"\d+")
_NON_ALNUM = re.compile(r"[^0-9A-Z]+")
_GTIN_KEY = re.compile(
    r"\b(ean|gtin|upc|isbn|jan|barcode|strichcode|artikelnummer \(ean\))\b", re.IGNORECASE
)


def is_placeholder(value: object) -> bool:
    """True when a field holds a "no value" phrase instead of real data."""
    return value is None or " ".join(str(value).split()).casefold() in _PLACEHOLDERS


def trusted_gtin(value: object) -> str | None:
    """GTIN-14 of a code that identifies a product, otherwise None.

    On top of the shared checksum rules this accepts ISBN-10, restores leading zeros that spreadsheets
    drop from UPC codes, and refuses the dummy codes that sellers type to satisfy a mandatory field.
    """
    text = re.sub(r"[\s\-.]", "", str(value or "")).upper()
    if re.fullmatch(r"\d{9}[\dX]", text) and (isbn := _isbn10_to_13(text)):
        text = isbn
    elif text.isdigit() and len(text) in (10, 11):
        text = text.zfill(12)
    gtin = normalize_gtin(text)
    if gtin is None or gtin in _DUMMY_GTINS or len(set(gtin.lstrip("0"))) <= 2:
        return None
    return gtin


def _isbn10_to_13(text: str) -> str | None:
    if sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(text)) % 11:
        return None
    body = "978" + text[:9]
    return body + str(-sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(body)) % 10)


def collect_gtins(
    gtins: Iterable[object] | None, attributes: Mapping[str, object] | None = None
) -> frozenset[str]:
    """All trustworthy GTINs from the identifier field and from identifier-like attributes."""
    found: set[str] = set()
    values: list[object] = list(gtins or ())
    for key, value in (attributes or {}).items():
        if _GTIN_KEY.search(str(key)):
            values.append(value)
    for value in values:
        for part in re.split(r"[,;|/]|\s{2,}|\s(?=\d{8,14}\b)", str(value)):
            if gtin := trusted_gtin(part):
                found.add(gtin)
    return frozenset(found)


def display_gtin(gtin14: str) -> str:
    """The 8 or 13 digits that are printed on the product."""
    return gtin14[6:] if gtin14.startswith("000000") else gtin14.removeprefix("0")


def compact(value: object) -> str:
    """Upper-case letters and digits only: "GSR 12V-15" and "gsr12v15" become equal."""
    return _NON_ALNUM.sub("", str(value or "").upper())


def normalize_part_number(value: object) -> str | None:
    """MPN or model number in comparable form, or None when it cannot identify a product."""
    if is_placeholder(value):
        return None
    code = compact(value)
    if len(code) < 3 or not _DIGITS.search(code) or len(set(code)) == 1 or len(code) > 30:
        return None
    return code


def is_distinctive(code: str) -> bool:
    """Long and mixed enough that two unrelated products are unlikely to share it."""
    letters = sum(c.isalpha() for c in code)
    digits = sum(c.isdigit() for c in code)
    return (len(code) >= 5 and letters >= 1 and digits >= 2) or digits >= 5


def normalize_brand(value: object) -> str | None:
    """Comparable brand name; None for empty fields and "unbranded" placeholders."""
    if is_placeholder(value):
        return None
    text = " ".join(str(value).split()).casefold()
    if text in _UNBRANDED:
        return None
    text = re.sub(r"[®™©]", "", text)
    stripped = " ".join(_COMPANY_SUFFIX.sub(" ", text).split())
    return re.sub(r"[^\w&+]+", " ", stripped or text).strip() or None


def same_brand(a: str, b: str) -> bool:
    ca, cb = a.replace(" ", ""), b.replace(" ", "")
    if ca == cb:
        return True
    short, long = sorted((a.split(), b.split()), key=len)
    return len("".join(short)) >= 3 and long[: len(short)] == short
