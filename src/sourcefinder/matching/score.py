# ruff: noqa: E501
"""Turns the comparison of one listing and one candidate into a confidence and a decision.

Two gates protect precision. The confidence (log-odds of all evidence, 0..100) has to reach the threshold, and
one of the named ways to an exact match has to apply. Confidence alone never approves anything.

The weights are hand-set and not calibrated. ``benchmark.py`` measures precision on real, labelled pairs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from ..models import VERSIONS, Candidate, Evidence, Verdict
from . import vocab
from .compare import VERSION_KINDS, Check, Level, compare, title_similarity, unsaid
from .facts import Product
from .images import ImageVerdict, Likeness

_PRIOR = -2.5  # a search hit is wrong more often than right
_MAX_REVIEW = 89.0
_MAX_REJECTED = 30.0
_MAX_CONTRADICTION = 75.0
_SEEN = 60.0  # what an image search found and nothing contradicts deserves a look

# Open questions that each way to an exact match settles by itself. Minor ones (see ``Check.minor``) are
# settled by every way but the last two. A pack count that only one side states is settled by none.
_SETTLED_BY_GTIN = {
    "measure",
    "dimensions",
    "size",
    "color",
    "color_differs",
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
    "versions",
    "amazon_versions",
    "wording",
    "swapped",
}
# Weaker: Amazon's search returned only this product for the EAN.
_SETTLED_BY_SEARCH = {
    "measure",
    "dimensions",
    "size",
    "color",
    "color_differs",
    "variant",
    "material",
    "flavor",
    "number",
    "edition",
    "model_partial",
    "bundle",
    "thin",
    "versions",
    "amazon_versions",
    "wording",
    "swapped",
}
_SETTLED_BY_MPN = {
    "number",
    "model_partial",
    "bundle",
    "versions",
    "amazon_versions",
    "wording",
}
_SETTLED_BY_MODEL = {"thin", "versions", "amazon_versions", "wording"}
# The same photo shows the same product. It does not show which size, length or pack count is sold.
_SETTLED_BY_PICTURE = {"thin", "bundle"}
_SETTLED_BY_MAIN_PICTURE = _SETTLED_BY_PICTURE | {"color", "material", "flavor", "model_partial"}


#: Stated only by Amazon, these are no open question if Amazon sells the product in one version only.
#: Sizes and pack counts are not among them: Amazon often has another size under the same photo
#: without saying so, and the seller may sell single pieces out of the pack.
_ONE_VERSION_SETTLES = {"color"}


@dataclass
class Assessment:
    candidate: Candidate
    product: Product
    checks: list[Check]
    title_score: float
    title_coverage: float  # share of the shorter title found in the other
    title_reverse: float  # share of the longer title found in the other
    unsaid: int = 0  # telling words of the listing that Amazon's title does not say
    unheard: int = 0  # and the reverse
    image: ImageVerdict | None = None
    images_missing: bool = False
    #: Amazon shows the same photo for another version, so the photo does not tell which one it is.
    shared_photo: bool = False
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


def is_other_version(a: Assessment) -> bool:
    """Rejected, but perhaps only because Amazon showed another size or colour of the right product."""
    return a.rejected and all(c.kind in VERSION_KINDS for c in a.checks if c.level is Level.HARD)


def sold_in_one_version(product: Product) -> bool:
    """Whether Amazon's page offers it in no other size or pack. Other colours show in the picture."""
    return product.one_version or bool(
        product.versions and all(vocab.IS_LOOK.search(c) for c in product.versions)
    )


def page_helps(a: Assessment) -> bool:
    """Whether the product's own page on Amazon could make this an exact match.

    It names size, colour and pack count, lists the product's other versions, or shows that there are
    none, and has all pictures. That helps if the product as such is right.
    """
    if has_details(a.candidate) or (a.rejected and not is_other_version(a)):
        return False
    same_photo = a.image is not None and a.image.likeness in (
        Likeness.SAME,
        Likeness.EDITED,
        Likeness.RECOLORED,
    )
    if not a.rejected and _could_be_exact(a, same_photo):
        return True
    same_model = bool(a.kinds & {"mpn", "model"}) and "brand" in a.kinds
    if not ((same_photo and a.title_score >= 0.45) or (same_model and a.title_score >= 0.5)):
        return False
    recolored = a.image is not None and a.image.likeness is Likeness.RECOLORED
    open_ones = [
        c
        for c in a.checks
        if c.level is Level.HARD
        or (c.level is Level.BLOCK and not c.minor and c.kind not in _SETTLED_BY_MAIN_PICTURE)
    ]
    if any(c.kind not in VERSION_KINDS | {"amazon_versions"} for c in open_ones):
        return False
    # What only the Amazon title states, the listing's page has to answer.
    return recolored or any(
        c.level is Level.HARD or c.only == "eBay" or c.kind == "color_differs" for c in open_ones
    )


def _could_be_exact(a: Assessment, same_photo: bool) -> bool:
    """If the page shows one version only, and also the seller's photo among its pictures."""
    if a.image is None:  # nothing to compare the page's pictures with
        return False
    if any(c.kind == "amazon_versions" for c in a.checks):  # the result page said so already
        return False
    best = replace(a, product=replace(a.product, one_version=True))
    if not same_photo:
        best.image = ImageVerdict(Likeness.SAME, 1.0, "", strong=True, main=False)
    decide(best)
    return best.way is not None


def listing_helps(a: Assessment) -> bool:
    """Whether the listing's own page on eBay could make this an exact match.

    It names what only Amazon's title says so far, such as the size and the pack count.
    """
    if a.rejected or a.contradictory or a.way:
        return False
    same_photo = a.image is not None and a.image.likeness is Likeness.SAME and a.image.strong
    same_model = bool(a.kinds & {"mpn", "model"}) and "brand" in a.kinds
    if not ((same_photo and a.title_score >= 0.5) or (same_model and a.title_score >= 0.6)):
        return False
    unknown = [c for c in a.open_questions if c.kind != "thin"]
    return bool(unknown) and all(c.only == "Amazon" or c.kind in _SAID_BY_LISTING for c in unknown)


#: Open questions that the page of the listing answers.
_SAID_BY_LISTING = {"versions", "amazon_versions", "color", "color_differs", "cut", "wording"}


def is_thin(candidate: Candidate) -> bool:
    """True for candidates that are little more than a title and a thumbnail, as image search delivers them."""
    return not (
        candidate.gtins
        or candidate.mpn
        or candidate.model
        or candidate.color
        or candidate.size
        or candidate.dimensions
        or candidate.quantity
        or has_details(candidate)
    )


def has_details(candidate: Candidate) -> bool:
    """Whether the product's own page has been read. A result page tells only that it has versions."""
    return bool(candidate.brand or candidate.attributes.keys() - {VERSIONS})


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
    result = Assessment(
        candidate,
        product,
        checks,
        score,
        coverage,
        reverse,
        unsaid(listing, product),
        unsaid(product, listing),
        only_hit=only_hit,
    )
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
    if a.only_hit and "gtin_search" in a.kinds:
        log_odds += 1.5
    if a.image:
        log_odds += {
            Likeness.SAME: (5.0 if a.image.main else 4.0) if a.image.strong else 1.5,
            Likeness.EDITED: 2.0,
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
    """The way that leads to an exact match, or None and what is still open."""
    blocks = [c for c in a.checks if c.level is Level.BLOCK]
    if a.rejected or a.contradictory:
        return None, blocks
    kinds, title = a.kinds, a.title_score
    likeness = a.image.likeness if a.image else None
    same_image = a.image is not None and likeness is Likeness.SAME and a.image.strong
    main_image = a.image is not None and same_image and a.image.main
    if a.image and likeness in (Likeness.DIFFERENT, Likeness.RECOLORED):
        blocks.append(Check("image", "Pictures", a.image.detail, level=Level.BLOCK))
    colour = {"color"} if main_image else set()

    def left(settled: set[str], *, minor: bool = True) -> list[Check]:
        return [c for c in blocks if c.kind not in settled and not (minor and c.minor)]

    if sold_in_one_version(a.product) and not a.shared_photo:
        blocks = [c for c in blocks if c.only != "Amazon" or c.kind not in _ONE_VERSION_SETTLES]

    brand = "brand" in kinds
    # Sellers copy wrong EANs, so the code needs a second witness.
    witness = title >= 0.45 or kinds & {"mpn", "model"} or same_image or (brand and title >= 0.25)
    if "gtin" in kinds and witness and not left(_SETTLED_BY_GTIN | {"thin", "cut"}):
        return "gtin", []
    if "gtin_search" in kinds and a.only_hit:
        witness = title >= (0.3 if same_image else 0.5 if brand else 0.6)
        if witness and not left(_SETTLED_BY_SEARCH):
            return "search", []
    if "mpn" in kinds and brand and title >= 0.4 and not left(_SETTLED_BY_MPN | colour):
        return "mpn", []
    if "model" in kinds and brand and title >= 0.6 and not left(_SETTLED_BY_MODEL | colour):
        return "model", []

    # Sellers word their titles freely, so with the same photo they only have to be about the same thing.
    if main_image:
        if title >= (0.4 if brand else 0.5) and not left(_SETTLED_BY_MAIN_PICTURE):
            return "image", []
    elif same_image and title >= 0.65 and not left(_SETTLED_BY_PICTURE):
        return "image", []
    details = kinds & {
        "number",
        "measure",
        "dimensions",
        "size",
        "quantity",
        "variant",
        "edition",
        "model",
        "model_weak",
    }
    # A badge, or perhaps another number on the pack: every detail in the titles has to agree.
    if (
        likeness is Likeness.EDITED
        and title >= (0.75 if brand or details else 0.9)
        and a.unsaid == 0
        and not left({"thin"}, minor=False)
    ):
        return "image", []
    if brand and details and not left({"thin", "versions"}, minor=False):
        # Both titles say the same, down to version, size and quantity.
        if title >= 0.92 and a.title_reverse >= 0.9 and a.unsaid == a.unheard == 0:
            return "title", []
        if likeness is Likeness.SIMILAR and title >= 0.85 and a.title_coverage >= 0.9:
            return "title", []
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
