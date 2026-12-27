"""Models to JSON and back. Default values are left out to keep the database small."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from typing import Any

from ..models import Candidate, Evidence, Listing, MatchResult, MatchStatus, Verdict


def _pack(obj: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in dataclasses.fields(obj):
        value = getattr(obj, f.name)
        if value is None or value is False or value == () or value == "" or value == {}:
            continue
        out[f.name] = dict(value) if f.name == "attributes" else value
    return out


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _unpack[T](cls: type[T], raw: dict[str, Any]) -> T:
    names = {f.name for f in dataclasses.fields(cls)}  # type: ignore[arg-type]
    return cls(**{k: tuple(v) if isinstance(v, list) else v for k, v in raw.items() if k in names})


def dump_listing(listing: Listing) -> str:
    return _dumps(_pack(listing))


def load_listing(text: str) -> Listing:
    return _unpack(Listing, {"listing_id": "", "seller": "", "title": "", **json.loads(text)})


def dump_candidate(candidate: Candidate) -> str:
    return _dumps(_pack(candidate))


def load_candidate(text: str) -> Candidate:
    return _unpack(Candidate, json.loads(text))


def dump_result(result: MatchResult) -> str:
    """Candidate, alternatives and evidence; the rest has its own columns."""
    return _dumps(
        {
            "candidate": _pack(result.candidate) if result.candidate else None,
            "alternatives": [_pack(c) for c in result.alternatives],
            "evidence": [[e.name, e.score, e.verdict.value, e.detail] for e in result.evidence],
        }
    )


def load_result(
    listing_id: str, status: str, confidence: float, error: str | None, text: str
) -> MatchResult:
    raw = json.loads(text)
    return MatchResult(
        listing_id=listing_id,
        status=MatchStatus(status),
        confidence=confidence,
        candidate=_unpack(Candidate, raw["candidate"]) if raw["candidate"] else None,
        alternatives=tuple(_unpack(Candidate, c) for c in raw["alternatives"]),
        evidence=tuple(Evidence(n, s, Verdict(v), d) for n, s, v, d in raw["evidence"]),
        error=error,
    )


def fingerprint(listing: Listing) -> str:
    """Changes when the seller changes what is being sold. Price does not count."""
    parts = (
        listing.title,
        sorted(listing.image_urls),
        sorted(listing.gtins),
        listing.brand,
        listing.mpn,
        listing.model,
        listing.color,
        listing.size,
        listing.dimensions,
        listing.quantity,
        listing.variation_id,
    )
    return hashlib.blake2b(_dumps(parts).encode(), digest_size=12).hexdigest()
