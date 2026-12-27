# ruff: noqa: E501
"""Turns the comparison of one listing and one candidate into a confidence and a decision.

Two gates protect precision. The confidence (log-odds of all evidence, 0..100) has to reach the threshold, and
one of the named ways to an exact match has to apply. Confidence alone never approves anything.

The weights are hand-set and not calibrated. ``benchmark.py`` measures precision on real, labelled pairs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..models import Candidate, Evidence, Verdict
from .compare import Check, Level, compare, title_similarity
from .facts import Product
from .images import ImageVerdict, Likeness

_PRIOR = -2.5  # a search hit is wrong more often than right
_MAX_REVIEW = 89.0
_MAX_REJECTED = 30.0
_MAX_CONTRADICTION = 75.0
_SEEN = 60.0  # what an image search found and nothing contradicts deserves a look

# Open questions that each way to an exact match settles by itself.
_SETTLED_BY_GTIN = {
    "measure",
    "dimensions",
    "size",
    "color",
    "variant",
    "material",
    "flavor",
    "number",
    "edition",
    "model_partial",
    "model_differs",
    "brand",
    "bundle",
    "target",
    "part",
}
# Weaker: Amazon's search returned only this product for the EAN.
_SETTLED_BY_SEARCH = {
    "measure",
    "dimensions",
    "size",
    "color",
    "variant",
    "number",
    "bundle",
    "thin",
}
_SETTLED_BY_MPN = {"number", "model_partial", "bundle"}


@dataclass
class Assessment:
    candidate: Candidate
    product: Product
    checks: list[Check]
    title_score: float
    title_coverage: float  # share of the shorter title found in the other
    title_reverse: float  # share of the longer title found in the other
    image: ImageVerdict | None = None
    images_missing: bool = False
    only_hit: bool = False  # no other product came back for the EAN
    confidence: float = 0.0
    way: str | None = (
        None  # "gtin", "search", "mpn", "model", "image" or "title" when it may become an exact match
    )
    open_questions: list[Check] = field(default_factory=list)

    @property
    def kinds(self) -> set[str]:
        return {c.kind for c in self.checks if c.verdict is Verdict.SUPPORT}

    @property
    def misused_gtin(self) -> bool:
        """The seller typed in the EAN of a completely different product."""
        disagrees = any(
            c.level is Level.HARD or (c.kind == "brand" and c.verdict is Verdict.CONFLICT)
            for c in self.checks
        )
        return (
            "gtin" in self.kinds
            and disagrees
            and self.title_score < 0.25
            and bool(self.product.words)
        )

    @property
    def rejected(self) -> bool:
        return (
            any(c.level is Level.HARD for c in self.checks) and "gtin" not in self.kinds
        ) or self.misused_gtin

    @property
    def contradictory(self) -> bool:
        """The GTIN agrees but something essential does not: only a person can tell which one is wrong."""
        return any(c.level is Level.HARD for c in self.checks) and "gtin" in self.kinds


def is_thin(candidate: Candidate) -> bool:
    """True for candidates that are little more than a title and a thumbnail, as image search delivers them."""
    return not (
        candidate.gtins
        or candidate.brand
        or candidate.mpn
        or candidate.model
        or candidate.color
        or candidate.size
        or candidate.dimensions
        or candidate.quantity
        or candidate.attributes
    )


def assess(
    listing: Product,
    candidate: Candidate,
    product: Product,
    *,
    wrong_gtin: bool = False,
    only_hit: bool = False,
) -> Assessment:
    checks = compare(listing, product)
    if wrong_gtin:
        note = "The EAN in the eBay listing belongs to a different product"
        checks.append(Check("wrong_gtin", "GTIN", note, level=Level.BLOCK, weight=-0.5))
    score, coverage, reverse = title_similarity(listing, product)
    if candidate.by_picture:
        note = "Google Lens found it by the picture"
        checks.append(Check("lens", "Google Lens", note, Verdict.SUPPORT, weight=0.7))
    if not product.words:
        checks.append(
            Check(
                "thin",
                "Product data",
                "The source gives no usable Amazon title",
                level=Level.BLOCK,
                weight=-1.0,
            )
        )
    elif product.cut or listing.cut:
        note = (
            f"The {'Amazon' if product.cut else 'eBay'} title is cut off and may hide a difference"
        )
        checks.append(Check("cut", "Product data", note, level=Level.BLOCK, weight=-0.3))
    elif is_thin(candidate):
        note = "The source gives little more than an Amazon title"
        checks.append(Check("thin", "Product data", note, level=Level.BLOCK, weight=-0.3))
    result = Assessment(candidate, product, checks, score, coverage, reverse, only_hit=only_hit)
    decide(result)
    return result


def decide(a: Assessment) -> None:
    """Fill in confidence, open questions and the way to an exact match."""
    log_odds = _PRIOR + sum(
        c.weight for c in a.checks if c.verdict is not Verdict.SUPPORT or c.kind in _IDENTITY
    )
    log_odds += min(
        1.5,
        sum(c.weight for c in a.checks if c.verdict is Verdict.SUPPORT and c.kind not in _IDENTITY),
    )
    if a.image:
        log_odds += {
            Likeness.SAME: 3.0 if a.image.strong else 1.5,
            Likeness.EDITED: 1.0,
            Likeness.RECOLORED: -2.0,
            Likeness.SIMILAR: 1.0,
            Likeness.UNCLEAR: 0.0,
            Likeness.DIFFERENT: -1.5,
        }[a.image.likeness]
    confidence = 100 / (1 + math.exp(-max(-30.0, min(30.0, log_odds))))

    a.way, a.open_questions = _way(a)
    if a.rejected:
        confidence = min(confidence, _MAX_REJECTED)
    elif a.contradictory:
        confidence = min(max(confidence, 60.0), _MAX_CONTRADICTION)
    elif a.way is None:
        confidence = min(confidence, _MAX_REVIEW)
        if _worth_a_look(a):
            confidence = max(confidence, _SEEN)
    a.confidence = round(confidence, 1)


def _worth_a_look(a: Assessment) -> bool:
    """Found by the picture: sellers word their titles freely, so few common words mean little.

    An image search also returns products that only look alike. The less the pictures prove, the
    more the titles have to agree.
    """
    if not a.candidate.by_picture:
        return False
    likeness = a.image.likeness if a.image else Likeness.UNCLEAR
    if likeness in (Likeness.SAME, Likeness.EDITED):
        return True
    if any(c.verdict is Verdict.CONFLICT for c in a.checks):
        return False
    needed = {Likeness.SIMILAR: 0.3, Likeness.UNCLEAR: 0.5}.get(likeness)
    return needed is not None and a.title_score >= needed


_IDENTITY = {"gtin", "gtin_search", "mpn", "model", "model_weak", "brand", "title"}


def _way(a: Assessment) -> tuple[str | None, list[Check]]:
    blocks = [c for c in a.checks if c.level is Level.BLOCK]
    if a.rejected or a.contradictory:
        return None, blocks
    kinds = a.kinds
    same_image = a.image is not None and a.image.likeness is Likeness.SAME and a.image.strong
    image_objects = a.image is not None and a.image.likeness in (
        Likeness.DIFFERENT,
        Likeness.RECOLORED,
    )
    if image_objects:
        assert a.image is not None
        blocks.append(Check("image", "Pictures", a.image.detail, level=Level.BLOCK))

    def left(settled: set[str]) -> list[Check]:
        return [c for c in blocks if c.kind not in settled]

    # Sellers copy wrong EANs, so the code needs a second witness.
    witness = (
        a.title_score >= 0.45
        or kinds & {"mpn", "model"}
        or same_image
        or ("brand" in kinds and a.title_score >= 0.25)
    )
    if "gtin" in kinds and witness and not left(_SETTLED_BY_GTIN | {"thin", "cut"}):
        return "gtin", []
    colour = (
        {"color"} if same_image and a.image and a.image.main else set()
    )  # the picture shows the colour
    if (
        "gtin_search" in kinds
        and a.only_hit
        and "brand" in kinds
        and a.title_score >= 0.5
        and not left(_SETTLED_BY_SEARCH)
    ):
        return "search", []
    if (
        "mpn" in kinds
        and "brand" in kinds
        and a.title_score >= 0.4
        and not left(_SETTLED_BY_MPN | colour)
    ):
        return "mpn", []
    if (
        "model" in kinds
        and "brand" in kinds
        and a.title_score >= 0.6
        and not left(colour | {"thin"})
    ):
        return "model", []
    if same_image and a.title_score >= 0.72 and a.title_coverage >= 0.75:
        # Without structured data nothing confirms the variant, so the title has to agree almost completely.
        enough = a.title_score >= 0.85 or ("brand" in kinds and a.title_score >= 0.8)
        if not left(colour | ({"thin"} if enough else set())):
            return "image", []
    details = kinds & {"number", "measure", "dimensions", "size", "quantity", "variant", "edition"}
    if (
        "brand" in kinds
        and details
        and a.title_score >= 0.92
        and a.title_reverse >= 0.9
        and not left({"thin"})
    ):
        return "title", []  # both titles say the same, down to version, size and quantity
    return None, left(colour)


def evidence(a: Assessment, *, images_enabled: bool) -> tuple[Evidence, ...]:
    """The reasons as the user sees them: conflicts first, then what is open, then what agrees."""
    order = {Level.HARD: 0, Level.BLOCK: 1, Level.INFO: 2}
    rows = [
        Evidence(c.name, c.score, c.verdict, c.detail)
        for c in sorted(a.checks, key=lambda c: order[c.level])
    ]
    if a.image:
        verdict = {
            Likeness.SAME: Verdict.SUPPORT,
            Likeness.EDITED: Verdict.NEUTRAL,
            Likeness.SIMILAR: Verdict.SUPPORT,
            Likeness.UNCLEAR: Verdict.NEUTRAL,
            Likeness.RECOLORED: Verdict.CONFLICT,
            Likeness.DIFFERENT: Verdict.CONFLICT,
        }[a.image.likeness]
        score = None if a.image.score is None else round(a.image.score, 3)
        rows.append(Evidence("Pictures", score, verdict, a.image.detail))
    elif a.images_missing and images_enabled:
        rows.append(Evidence("Pictures", None, Verdict.NEUTRAL, "No picture could be compared"))
    return tuple(rows)
