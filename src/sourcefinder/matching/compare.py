# ruff: noqa: E501
"""Compares one listing with one candidate, fact by fact, without images.

Each comparison yields a ``Check``. A HARD check means "different product". A BLOCK check means "cannot be
confirmed", which rules out an automatic match unless stronger evidence settles that very question. It is
``minor`` if versions of this kind of product do not differ in it, or if only the longer Amazon title goes into it.
Then the same main picture or a model number settles it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import Enum

from rapidfuzz import fuzz

from ..models import Verdict
from . import vocab
from .brands import find_brands
from .codes import display_gtin, is_distinctive, same_brand
from .facts import Product
from .text import Dims, Facts, canonical_token


class Level(Enum):
    INFO = 0
    BLOCK = 1
    HARD = 2


@dataclass(frozen=True)
class Check:
    kind: str
    name: str
    detail: str
    verdict: Verdict = Verdict.NEUTRAL
    level: Level = Level.INFO
    score: float | None = None
    weight: float = 0.0  # log-odds added to the confidence
    minor: bool = False
    #: "eBay" or "Amazon" if only that side states it.
    only: str = ""


def _support(kind: str, name: str, detail: str, weight: float, score: float = 1.0) -> Check:
    return Check(kind, name, detail, Verdict.SUPPORT, Level.INFO, score, weight)


def _hard(kind: str, name: str, detail: str) -> Check:
    return Check(kind, name, detail, Verdict.CONFLICT, Level.HARD, 0.0, -6.0)


def _block(
    kind: str, name: str, detail: str, weight: float = -0.6, *, minor: bool = False
) -> Check:
    if minor:
        weight = max(weight, -0.1)
    only = next((side for side in ("eBay", "Amazon") if f"only on {side}" in detail), "")
    return Check(kind, name, detail, Verdict.NEUTRAL, Level.BLOCK, None, weight, minor, only)


# Measurements whose absence on one side leaves open which variant is meant.
_VARIANT_KINDS = {"length", "inch", "mass", "volume", "storage", "charge", "dpi", "grammage"}
#: Of these it depends on the goods: a cable has a length, a lamp just happens to have one.
_GOODS = {
    "length": "length",
    "inch": "inch",
    "mass": "content",
    "volume": "content",
    "power": "electric",
    "voltage": "electric",
    "light": "electric",
    "kelvin": "electric",
    "charge": "electric",
}
_KIND_LABEL = {
    "length": ("Length", "mm"),
    "inch": ("Screen or tool size", "inch"),
    "mass": ("Weight", "g"),
    "volume": ("Volume", "ml"),
    "storage": ("Storage", "GB"),
    "power": ("Power", "W"),
    "energy": ("Energy", "Wh"),
    "voltage": ("Voltage", "V"),
    "current": ("Current", "A"),
    "charge": ("Battery capacity", "mAh"),
    "light": ("Brightness", "lm"),
    "kelvin": ("Colour temperature", "K"),
    "frequency": ("Frequency", "Hz"),
    "pressure": ("Pressure", "bar"),
    "pixels": ("Resolution", "MP"),
    "dpi": ("Resolution", "dpi"),
    "percent": ("Percentage", "%"),
    "area": ("Area", "m²"),
    "grammage": ("Paper or fabric weight", "g/m²"),
    "denier": ("Thickness", "den"),
    "duration": ("Duration", "h"),
}


def compare(listing: Product, candidate: Product) -> list[Check]:
    checks: list[Check] = []
    for part in (
        _gtins,
        _brands,
        _models,
        _quantity,
        _measures,
        _dimensions,
        _sizes,
        _colors,
        _facets,
        _axes,
        _codes,
        _editions,
        _targets,
        _numbers,
        _features,
        _bundle,
        _negated,
        _types,
        _direction,
        _swapped_words,
        _wording,
        _versions,
        _title,
    ):
        checks.extend(part(listing, candidate))
    return [*checks, *_amazon_versions(candidate, checks)]


#: Facts by which versions of one product differ.
VERSION_KINDS = frozenset(
    (
        "size",
        "color",
        "color_differs",
        "quantity",
        "measure",
        "dimensions",
        "flavor",
        "edition",
        "variant",
        "feature",
        "swapped",
    )
)


def _amazon_versions(candidate: Product, checks: list[Check]) -> list[Check]:
    """Amazon sells it in several sizes, for example, and nothing says that this is the right one."""
    choices = [c for c in candidate.versions or () if c and not vocab.IS_LOOK.search(c)]
    agreed = VERSION_KINDS - {"color", "color_differs"}
    if not choices or any(c.verdict is Verdict.SUPPORT and c.kind in agreed for c in checks):
        return []
    detail = (
        f"Amazon sells it in several versions ({', '.join(choices)}), and the listing names none"
    )
    return [_block("amazon_versions", "Versions", detail, -0.3)]


def _is_minor(kind: str, a: Product, b: Product) -> bool:
    """Whether this measure is only a detail of these goods, not what tells their versions apart."""
    if kind in ("dpi", "percent"):
        return True
    goods = _GOODS.get(kind, "dimensions" if kind == "dimensions" else "")
    return bool(goods) and not vocab.sold_by(goods, (*a.title.goods, *b.title.goods))


def _fmt(values: object) -> str:
    items = sorted(values) if isinstance(values, (set, frozenset)) else list(values)  # type: ignore[call-overload]
    return ", ".join(f"{v:g}" if isinstance(v, float) else str(v) for v in items)


# --- identity --------------------------------------------------------------------------------------
def _gtins(a: Product, b: Product) -> list[Check]:
    if not a.gtins or not b.gtins:
        return []
    shared = a.gtins & b.gtins
    if b.gtins_from_search:
        # Amazon returned the product for this code, but it also lists similar products when it has no exact hit.
        return (
            [
                _support(
                    "gtin_search",
                    "GTIN",
                    f"Amazon finds it under the EAN/GTIN {display_gtin(min(shared))}",
                    3.0,
                    0.7,
                )
            ]
            if shared
            else []
        )
    if shared:
        return [_support("gtin", "GTIN", f"Same EAN/GTIN {display_gtin(min(shared))}", 6.5)]
    detail = f"eBay {_fmt({display_gtin(g) for g in a.gtins})}, Amazon {_fmt({display_gtin(g) for g in b.gtins})}"
    if _has_own_label(a):
        # Whoever sells unbranded goods buys a code of his own for them.
        return [_block("gtin_differs", "GTIN", detail, -1.5, minor=True)]
    return [_hard("gtin", "GTIN", detail)]


def _has_own_label(listing: Product) -> bool:
    """No brand, or one that only the seller's own field mentions and nobody knows."""
    if listing.title.brands:
        return False
    brand = listing.brand
    return not brand or not (_names_brand(listing, brand) or find_brands(brand.split()))


def _names_brand(product: Product, brand: str) -> bool:
    return f" {brand} " in f" {product.title.folded} "


def _brands(a: Product, b: Product) -> list[Check]:
    names_a = {a.brand} if a.brand else set(a.title.brands)
    names_b = {b.brand} if b.brand else set(b.title.brands)
    if names_a and names_b:
        shared = next((x for x in sorted(names_a) for y in names_b if same_brand(x, y)), None)
        shared = shared or next((x for x in sorted(names_a) if _names_brand(b, x)), None)
        shared = shared or next((y for y in sorted(names_b) if _names_brand(a, y)), None)
        if shared:
            return [_support("brand", "Brand", f"Same brand: {shared}", 0.8)]
        detail = f"eBay {_fmt(names_a)}, Amazon {_fmt(names_b)}"
        if _has_own_label(a) and not find_brands(" ".join(sorted(names_b)).split()):
            # The same unbranded product under two labels.
            return [_block("brand_differs", "Brand", detail, -1.0, minor=True)]
        return [Check("brand", "Brand", detail, Verdict.CONFLICT, Level.BLOCK, 0.0, -3.0)]
    if names_a or names_b:
        known, other, where = (names_a, b, "eBay") if names_a else (names_b, a, "Amazon")
        if shared := next((x for x in sorted(known) if _names_brand(other, x)), None):
            return [_support("brand", "Brand", f"{shared} appears in both titles", 0.8)]
        return [
            Check(
                "brand_unknown",
                "Brand",
                f"Brand {_fmt(known)} is stated only on {where}",
                weight=-0.4,
            )
        ]
    if (word := b.title.opening) and _names_brand(a, word):
        return [
            _support(
                "brand",
                "Brand",
                f'The Amazon title starts with "{word}", which is also in the eBay title',
                0.5,
                0.7,
            )
        ]
    return []


def _similar_shape(a: str, b: str) -> bool:
    """WH1000XM4 and WH1000XM5 follow one naming scheme, so they are two models of one maker."""
    if a == b:
        return False
    prefix = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        prefix += 1
    if len(a) == len(b) >= 5 and _pattern(a) == _pattern(b) and fuzz.ratio(a, b) >= 50:
        return True
    if min(len(a), len(b)) >= 6 and fuzz.ratio(a, b) >= 90:  # SV12161 and S12161
        return True
    return prefix >= 2 and abs(len(a) - len(b)) <= 3 and fuzz.ratio(a, b) >= 60


def _pattern(code: str) -> str:
    return "".join("9" if c.isdigit() else "A" for c in code)


def _models(a: Product, b: Product) -> list[Check]:
    a_all = a.part_numbers | a.title.models
    b_all = b.part_numbers | b.title.models
    if not a_all or not b_all:
        return []
    exact = set(a_all & b_all)
    exact |= {m for m in a_all if m in b.title.joined} | {m for m in b_all if m in a.title.joined}
    strong = {m for m in exact if is_distinctive(m)}
    field_match = {m for m in a.part_numbers & b.part_numbers if is_distinctive(m)}

    # A second, different model number in the titles outweighs a shared one ("S7 mit Hülle S8").
    rest_a, rest_b = a.title.models - exact, b.title.models - exact
    rest_a = frozenset(m for m in rest_a if not any(m in e or e in m for e in exact))
    rest_b = frozenset(m for m in rest_b if not any(m in e or e in m for e in exact))
    clash = next(
        ((x, y) for x in sorted(rest_a) for y in sorted(rest_b) if _similar_shape(x, y)), None
    )
    if clash:
        return [_hard("model", "Model number", f"eBay {clash[0]}, Amazon {clash[1]}")]
    if field_match:
        return [_support("mpn", "Part number", f"Same manufacturer number {min(field_match)}", 4.0)]
    if strong:
        return [_support("model", "Model number", f"Same model number {max(strong, key=len)}", 3.0)]
    if exact:
        return [
            _support(
                "model_weak", "Model number", f"Same short code {max(exact, key=len)}", 1.0, 0.6
            )
        ]

    contained = next(
        (
            (x, y)
            for x in sorted(a_all)
            for y in sorted(b_all)
            if min(len(x), len(y)) >= 5
            and is_distinctive(min(x, y, key=len))
            and (x.startswith(y) or y.startswith(x))
        ),
        None,
    )
    if contained:
        return [
            _block(
                "model_partial",
                "Model number",
                f"eBay {contained[0]}, Amazon {contained[1]}: one extends the other",
                1.0,
            )
        ]
    for left, right in (
        (a.title.models, b.title.models),
        (a.part_numbers, b.part_numbers),
        (a_all, b_all),
    ):
        for x in sorted(left):
            for y in sorted(right):
                if _similar_shape(x, y):
                    return [_hard("model", "Model number", f"eBay {x}, Amazon {y}")]
    if a.part_numbers and b.part_numbers and a.brand and b.brand and same_brand(a.brand, b.brand):
        x, y = min(a.part_numbers, key=len), min(b.part_numbers, key=len)
        if is_distinctive(x) and is_distinctive(y):
            return [_hard("model", "Part number", f"Same brand but eBay {x}, Amazon {y}")]
    # Sellers put numbers of their own into the field, so it is no match for a number in a title.
    comparable = (a.title.models and b.title.models) or (a.part_numbers and b.part_numbers)
    return [
        _block(
            "model_differs",
            "Model number",
            f"eBay {_fmt(sorted(a_all)[:3])}, Amazon {_fmt(sorted(b_all)[:3])}",
            -1.0,
            minor=not comparable,
        )
    ]


# --- how many, how big -----------------------------------------------------------------------------
def _quantity(a: Product, b: Product) -> list[Check]:
    checks = []
    pa, pb = a.title.pairs, b.title.pairs
    if pa and pb and pa != pb:
        return [_hard("quantity", "Pack quantity", f"eBay {pa} pairs, Amazon {pb} pairs")]
    if (pa or pb) and not (pa and pb) and max(pa or 0, pb or 0) > 1:
        checks.append(
            _block(
                "quantity",
                "Pack quantity",
                f"{max(pa or 0, pb or 0)} pairs stated on one side only",
            )
        )
    if batteries := _batteries(a, b):
        return [*checks, batteries]
    qa, qb = a.counts, b.counts
    if not qa and not qb:
        return checks
    many_a, many_b = bool(qa - {1}), bool(qb - {1})
    if not many_a and not many_b:
        return checks
    parts_a, parts_b = _only_parts(a), _only_parts(b)
    if parts_b and (not qa or a.counts_weak):  # "Mikroskop-Set mit 52 Teilen"
        detail = f"{_fmt(qb)} parts stated only on Amazon"
        return [*checks, _block("quantity", "Parts of the set", detail, minor=True)]
    if qa and qb:
        if qa == qb and len(qa) == 1:
            return [*checks, _support("quantity", "Pack quantity", f"Both contain {_fmt(qa)}", 0.5)]
        if qa & qb:
            detail = f"Unclear: eBay {_fmt(qa)}, Amazon {_fmt(qb)}"
            return [*checks, _block("quantity", "Pack quantity", detail)]
        detail = f"eBay {_fmt(qa)}, Amazon {_fmt(qb)}"
        if a.counts_weak or b.counts_weak or parts_a != parts_b:
            return [*checks, _block("quantity", "Pack quantity", detail, -1.5)]
        return [_hard("quantity", "Pack quantity", detail)]
    where, values = ("eBay", qa) if qa else ("Amazon", qb)
    first = (b if qa else a).title.tokens[:1]
    if len(values) == 1 and first == (f"{min(values)}",):  # "10 Staubsaugerbeutel"
        return [
            *checks,
            _support("quantity", "Pack quantity", f"Both contain {_fmt(values)}", 0.5),
        ]
    detail = f"{_fmt(values)} stated only on {where}"
    return [*checks, _block("quantity", "Pack quantity", detail, -1.5)]


def _only_parts(product: Product) -> bool:
    return product.title.only_parts and product.counts == product.title.counts


def _batteries(a: Product, b: Product) -> Check | None:
    """ "2x 2,0 Ah": the batteries that come with a tool, or a pack of batteries."""
    ba, bb = a.title.batteries, b.title.batteries
    if ba == bb:
        return None
    detail = f"eBay {_fmt(ba) or 'not stated'}, Amazon {_fmt(bb) or 'not stated'}"
    if ba and bb:
        return _hard("quantity", "Batteries", detail)
    stated, other = (ba, b) if ba else (bb, a)
    if stated & other.counts:
        return None
    if other.counts and not other.counts_weak and not _only_parts(other):
        return _hard("quantity", "Pack quantity", detail)
    detail = f"{_fmt(stated)} stated only on {'eBay' if ba else 'Amazon'}"
    return _block("quantity", "Batteries", detail)


def _close(x: float, y: float, tolerance: float = 0.03) -> bool:
    return abs(x - y) <= tolerance * max(abs(x), abs(y))


def _unmatched(values: frozenset[float], others: frozenset[float]) -> set[float]:
    return {v for v in values if not any(_close(v, o) for o in others)}


def _measures(a: Product, b: Product) -> list[Check]:
    checks = []
    ma, mb = dict(a.title.measures), dict(b.title.measures)
    # "15.6 inch" and "39.6 cm" are the same statement.
    for x, y in ((ma, mb), (mb, ma)):
        if "inch" in x and "inch" not in y and "length" in y:
            y["inch"] = frozenset(v / 25.4 for v in y["length"])
    for kind in sorted(set(ma) | set(mb)):
        if kind not in _KIND_LABEL:
            continue
        label, unit = _KIND_LABEL[kind]
        va, vb = ma.get(kind, frozenset()), mb.get(kind, frozenset())
        rest_a, rest_b = _unmatched(va, vb), _unmatched(vb, va)
        if va and vb:
            if rest_a and rest_b:
                checks.append(
                    _hard(
                        "measure",
                        label,
                        f"eBay {_fmt(rest_a)} {unit}, Amazon {_fmt(rest_b)} {unit}",
                    )
                )
            elif len(rest_a) + len(rest_b) and kind in _VARIANT_KINDS:
                checks.append(
                    _block(
                        "measure",
                        label,
                        f"{_fmt(rest_a or rest_b)} {unit} stated only on {'eBay' if rest_a else 'Amazon'}",
                        minor=_is_minor(kind, a, b),
                    )
                )
            else:
                checks.append(_support("measure", label, f"Both {_fmt(va & vb or va)} {unit}", 0.4))
            continue
        soft = (b if va else a).soft_measures.get(kind, frozenset())
        stated, where = (va, "eBay") if va else (vb, "Amazon")
        if stated and all(_says_number(v, b if va else a) for v in stated):  # "42/44/45"
            checks.append(_support("measure", label, f"Both {_fmt(stated)} {unit}", 0.4))
        elif soft:
            if _unmatched(stated, soft):
                checks.append(
                    _block(
                        "measure",
                        label,
                        f"Title says {_fmt(stated)} {unit}, attributes say {_fmt(soft)} {unit}",
                        -1.5,
                        minor=_is_minor(kind, a, b),
                    )
                )
            else:
                checks.append(_support("measure", label, f"Both {_fmt(stated)} {unit}", 0.4))
        elif kind in _VARIANT_KINDS:
            detail = f"{_fmt(stated)} {unit} stated only on {where}"
            checks.append(_block("measure", label, detail, minor=_is_minor(kind, a, b)))
        elif where == "eBay" and kind in {
            "power",
            "voltage",
            "light",
            "kelvin",
            "denier",
            "percent",
        }:
            detail = f"{_fmt(stated)} {unit} stated only on eBay"
            checks.append(_block("measure", label, detail, -0.3, minor=_is_minor(kind, a, b)))
    return checks


def _says_number(value: float, other: Product) -> bool:
    """Whether the other title has this measure without its unit."""
    return any(f"{value / unit:g}" in other.title.numbers for unit in (1, 10, 1000))


def _is_measure(number: str, other: Product) -> bool:
    """And the reverse: the other title has this number as a measure."""
    values = {v for stated in other.title.measures.values() for v in stated}
    return number.isdigit() and any(int(number) * unit in values for unit in (1, 10, 1000))


def _dims_match(x: Dims, y: Dims) -> bool:
    for vx in x.variants():
        for vy in y.variants():
            short, long = sorted((vx, vy), key=len)
            remaining = list(long)
            for value in short:
                hit = next((r for r in remaining if _close(value, r)), None)
                if hit is None:
                    break
                remaining.remove(hit)
            else:
                return True
    return False


def _dims_text(dims: tuple[Dims, ...]) -> str:
    return "; ".join(
        " x ".join(f"{v:g}" for v in d.values) + (f" {d.unit}" if d.unit else "") for d in dims[:2]
    )


def _dimensions(a: Product, b: Product) -> list[Check]:
    da, db = a.title.dims, b.title.dims
    if da and db:
        rest_a = tuple(d for d in da if not any(_dims_match(d, e) for e in db))
        rest_b = tuple(d for d in db if not any(_dims_match(d, e) for e in da))
        if rest_a and rest_b:
            return [
                _hard(
                    "dimensions",
                    "Dimensions",
                    f"eBay {_dims_text(rest_a)}, Amazon {_dims_text(rest_b)}",
                )
            ]
        if rest_a or rest_b:
            return [
                _block(
                    "dimensions",
                    "Dimensions",
                    f"{_dims_text(rest_a or rest_b)} stated only on {'eBay' if rest_a else 'Amazon'}",
                    minor=_is_minor("dimensions", a, b),
                )
            ]
        return [_support("dimensions", "Dimensions", f"Both {_dims_text(da)}", 0.5)]
    if not da and not db:
        return []
    stated, soft, where = (da, b.soft_dims, "eBay") if da else (db, a.soft_dims, "Amazon")
    if soft:
        if any(_dims_match(d, e) for d in stated for e in soft):
            return [_support("dimensions", "Dimensions", f"Both {_dims_text(stated)}", 0.5)]
        return [
            _block(
                "dimensions",
                "Dimensions",
                f"Title says {_dims_text(stated)}, attributes say {_dims_text(soft)}",
                -1.2,
                minor=_is_minor("dimensions", a, b),
            )
        ]
    detail = f"{_dims_text(stated)} stated only on {where}"
    return [_block("dimensions", "Dimensions", detail, minor=_is_minor("dimensions", a, b))]


def _sizes(a: Product, b: Product) -> list[Check]:
    if not a.sizes and not b.sizes:
        return []
    if a.sizes and b.sizes:
        if a.sizes == b.sizes:
            return [_support("size", "Size", f"Both {_fmt(a.sizes)}", 0.5)]
        if a.sizes & b.sizes:
            return [
                _block("size", "Size", f"Unclear: eBay {_fmt(a.sizes)}, Amazon {_fmt(b.sizes)}")
            ]
        lettered = [any(c.isalpha() for c in s) for s in (min(a.sizes), min(b.sizes))]
        if lettered[0] != lettered[1]:  # "M" and "38" may be the same size
            return [_block("size", "Size", f"eBay {_fmt(a.sizes)}, Amazon {_fmt(b.sizes)}")]
        return [_hard("size", "Size", f"eBay {_fmt(a.sizes)}, Amazon {_fmt(b.sizes)}")]
    where, stated, other = ("eBay", a.sizes, b) if a.sizes else ("Amazon", b.sizes, a)
    if _plain_size(other, stated):
        return [_support("size", "Size", f"Both {_fmt(stated)}", 0.4)]
    return [_block("size", "Size", f"{_fmt(stated)} stated only on {where}")]


def _plain_size(product: Product, stated: frozenset[str]) -> bool:
    """ "Sandale Beige 39" does not say what the 39 is. The other side does."""
    plain = {n for n in product.title.numbers if n.isdigit() and len(n) in (2, 3)}
    return not product.sizes and plain == stated


# --- variants --------------------------------------------------------------------------------------
def _related(x: frozenset[str], y: frozenset[str], close: list[set[str]]) -> bool:
    return all(any(p == q or {p, q} in close for q in y) for p in x) and all(
        any(p == q or {p, q} in close for p in x) for q in y
    )


def _colors(a: Product, b: Product) -> list[Check]:
    if a.color_options or b.color_options:
        chosen = b.colors if a.color_options else a.colors
        if chosen and not chosen & (a.colors if a.color_options else b.colors):
            return [_hard("color", "Colour", f"eBay {_fmt(a.colors)}, Amazon {_fmt(b.colors)}")]
        return [
            _block(
                "color",
                "Colour",
                "The offer lists several colours and does not say which one is meant",
            )
        ]
    if a.color_text or b.color_text:
        if a.color_text and a.color_text == b.color_text:
            return [_support("color", "Colour", f"Both {a.color_text}", 0.5)]
        left, right = a.color_text or _fmt(a.colors), b.color_text or _fmt(b.colors)
        if not left or not right:
            return [
                _block(
                    "color",
                    "Colour",
                    f"{left or right} stated only on {'eBay' if left else 'Amazon'}",
                    -0.3,
                )
            ]
        if (f" {b.color_text} " in f" {a.title.folded} " and b.color_text) or (
            f" {a.color_text} " in f" {b.title.folded} " and a.color_text
        ):
            return [_support("color", "Colour", f"Both {a.color_text or b.color_text}", 0.5)]
        # "Nebula" and "blue" may be the same or not: that takes more than a shared photo.
        kind = "color" if "multicolor" in a.colors | b.colors else "color_differs"
        return [_block(kind, "Colour", f"eBay {left}, Amazon {right}", -1.0)]
    if not a.colors and not b.colors:
        return []
    if a.colors and b.colors:
        if a.colors == b.colors:
            return [_support("color", "Colour", f"Both {_fmt(a.colors)}", 0.5)]
        if (
            "multicolor" in a.colors | b.colors
        ):  # sellers also use it for "several colours available"
            detail = f"eBay {_fmt(a.colors)}, Amazon {_fmt(b.colors)}"
            return [_block("color", "Colour", detail, -0.6)]
        if not a.colors & b.colors and not _related(a.colors, b.colors, vocab.CLOSE_COLORS):
            return [_hard("color", "Colour", f"eBay {_fmt(a.colors)}, Amazon {_fmt(b.colors)}")]
        ours, theirs = a.colors - b.colors, b.colors - a.colors
        if ours and theirs and not _related(ours, theirs, vocab.CLOSE_COLORS):
            # "Silver, blue" and "silver, red" share only what both versions have.
            detail = f"eBay {_fmt(a.colors)}, Amazon {_fmt(b.colors)}"
            return [_block("color_differs", "Colour", detail, -1.0)]
        return [
            _block(
                "color",
                "Colour",
                f"Similar but not equal: eBay {_fmt(a.colors)}, Amazon {_fmt(b.colors)}",
                -0.3,
            )
        ]
    where = "eBay" if a.colors else "Amazon"
    return [_block("color", "Colour", f"{_fmt(a.colors or b.colors)} stated only on {where}", -0.3)]


def _facets(a: Product, b: Product) -> list[Check]:
    checks = []
    if a.materials and b.materials:
        if a.materials & b.materials:
            checks.append(
                _support("material", "Material", f"Both {_fmt(a.materials & b.materials)}", 0.3)
            )
        elif not _related(a.materials, b.materials, vocab.CLOSE_MATERIALS):
            checks.append(
                _block(
                    "material",
                    "Material",
                    f"eBay {_fmt(a.materials)}, Amazon {_fmt(b.materials)}",
                    -2.0,
                )
            )
    if a.flavors and b.flavors:
        if a.flavors == b.flavors:
            checks.append(_support("flavor", "Flavour or scent", f"Both {_fmt(a.flavors)}", 0.5))
        elif a.flavors & b.flavors:
            checks.append(
                _block(
                    "flavor",
                    "Flavour or scent",
                    f"eBay {_fmt(a.flavors)}, Amazon {_fmt(b.flavors)}",
                )
            )
        else:
            checks.append(
                _hard(
                    "flavor",
                    "Flavour or scent",
                    f"eBay {_fmt(a.flavors)}, Amazon {_fmt(b.flavors)}",
                )
            )
    elif a.flavors or b.flavors:
        checks.append(
            _block(
                "flavor",
                "Flavour or scent",
                f"{_fmt(a.flavors or b.flavors)} stated only on {'eBay' if a.flavors else 'Amazon'}",
            )
        )
    return checks


_AXIS_LABEL = {
    "gender": "Target group",
    "side": "Side",
    "position": "Position",
    "sheen": "Finish",
    "light": "Light colour",
    "layout": "Keyboard layout",
    "shade": "Shade",
    "bed": "Bed size",
    "scale": "Size",
    "hardness": "Hardness",
    "coffee": "Coffee",
    "filling": "Filling",
    "condition": "Condition",
    "ruling": "Pattern",
    "perfume": "Kind of perfume",
    "resolution": "Resolution",
    "form": "Form",
}
#: If only one side states one of these, the versions still differ in it.
_AXIS_MATTERS = frozenset(("side", "position", "layout", "bed", "coffee", "filling", "condition"))


def _axes(a: Product, b: Product) -> list[Check]:
    checks = []
    for axis, label in _AXIS_LABEL.items():
        va, vb = a.axes.get(axis, frozenset()), b.axes.get(axis, frozenset())
        if va and vb and not va & vb:
            checks.append(_hard("variant", label, f"eBay {_fmt(va)}, Amazon {_fmt(vb)}"))
        elif va and vb and axis == "gender":
            continue  # "Herren" and "Herren und Damen"
        elif va and vb and va != vb:
            checks.append(_block("variant", label, f"eBay {_fmt(va)}, Amazon {_fmt(vb)}"))
        elif va != vb and axis == "shade" and a.colors & b.colors:
            # "Grau" may be the light grey one. The picture would show it.
            detail = f"{_fmt(va or vb)} stated only on {'eBay' if va else 'Amazon'}"
            checks.append(_block("variant", label, detail, minor=True))
        elif va != vb and axis in _AXIS_MATTERS:
            detail = f"{_fmt(va or vb)} stated only on {'eBay' if va else 'Amazon'}"
            checks.append(_block("variant", label, detail))
    return checks


def _swapped_words(a: Product, b: Product) -> list[Check]:
    """Titles that agree but for a word or two in the same place, as those of two versions do.

    "..., 190 cm breit, Leinen" and "..., 190 cm breit, Taube": the seller used the title of one version,
    and Amazon shows the other. No list of words knows all such names.
    """
    x, y = a.title.wording, b.title.wording
    if len(x) < 3 or len(y) < 3:
        return []
    steps = SequenceMatcher(None, x, y, autojunk=False).get_opcodes()
    equal = sum(i2 - i1 for tag, i1, i2, _, _ in steps if tag == "equal")
    if equal < max(3, _MOSTLY_EQUAL * min(len(x), len(y))):
        return []
    for tag, i1, i2, j1, j2 in steps:
        if tag != "replace" or i2 - i1 > 3 or j2 - j1 > 3:
            continue
        # "Black and white, black frame" and "black and white, white frame" name the same colours.
        mine, other = (
            frozenset(vocab.COLORS.get(w, "") for w in side) for side in (x[i1:i2], y[j1:j2])
        )
        if len(mine) == len(other) == 1 and "" not in mine | other and mine != other:
            detail = f"eBay {_fmt(mine)} where Amazon says {_fmt(other)}"
            if not _related(mine, other, vocab.CLOSE_COLORS):
                return [_block("swapped", "Wording", detail, -1.0)]
        ours, theirs = (
            [
                w
                for w in side
                if not _said_by(w, other)
                and vocab.COLORS.get(w) not in other.colors
                and not _SHOP_CODE.fullmatch(w)  # "LG000027" is compared as a model number
            ]
            for side, other in ((x[i1:i2], b), (y[j1:j2], a))
        )
        # Colours and materials have rules of their own, and "black" for "wireless" is no swap.
        known = any(all(w in table for w in ours + theirs) for table in _COMPARED_WORDS)
        named = [all(any(w in t for t in _COMPARED_WORDS) for w in side) for side in (ours, theirs)]
        common = [all(w in vocab.SYNONYMS for w in side) for side in (ours, theirs)]
        apart = (named[0] and common[1]) or (named[1] and common[0])
        if ours and theirs and not known and not apart:
            detail = f'eBay says "{" ".join(ours)}" where Amazon says "{" ".join(theirs)}"'
            return [_block("swapped", "Wording", detail, -0.8)]
    return []


_SHOP_CODE = re.compile(r"(?=.*[a-z])(?=.*\d)[a-z0-9]{5,}")
_COMPARED_WORDS = (vocab.COLORS, vocab.MATERIALS, *vocab.AXES.values())
#: Share of the shorter title that has to stand in the other one in the same order.
_MOSTLY_EQUAL = 0.6


def _negated(a: Product, b: Product) -> list[Check]:
    """ "Dimmable" and "not dimmable", "with lid" and "without lid"."""
    for ours, theirs, us, them in ((a, b, "eBay", "Amazon"), (b, a, "Amazon", "eBay")):
        for word in sorted(ours.title.negated - theirs.title.negated):
            if any(w == word or (len(word) > 5 and w.startswith(word[:-1])) for w in theirs.words):
                detail = f'{us} says "without" or "not {word}", {them} says "{word}"'
                return [_block("variant", "Feature", detail, -1.5)]
    return []


def _types(a: Product, b: Product) -> list[Check]:
    """ "Typ C" and "Typ D" batteries, "Typ 1" and "Typ 2" plugs."""
    ours, theirs = a.title.types, b.title.types
    if ours and theirs and not ours & theirs:
        return [_hard("variant", "Type", f"eBay {_fmt(ours)}, Amazon {_fmt(theirs)}")]
    return []


def _direction(a: Product, b: Product) -> list[Check]:
    for x, y in sorted(a.title.ways):
        if x != y and (y, x) in b.title.ways and (x, y) not in b.title.ways:
            detail = f"eBay from {x} to {y}, Amazon from {y} to {x}"
            return [_block("variant", "Direction", detail, -1.5)]
    return []


def _wording(a: Product, b: Product) -> list[Check]:
    """The same photo, but the listing is mostly about something that Amazon's title does not say.

    Shops use one photo for the armchair and the sofa of a series. If Amazon's title is simply shorter,
    nothing speaks against it.
    """
    _, shorter, longer = title_similarity(a, b)
    ours_is_shorter = sum(a.words.values()) <= sum(b.words.values())
    ours, theirs = (shorter, longer) if ours_is_shorter else (longer, shorter)
    if ours >= _MOSTLY_COVERED or theirs >= _ALL_COVERED:
        return []
    said = [w for w in a.words if w not in _BARE_LABELS and not _said_by(w, b)]
    if not said:
        return []
    detail = f'Amazon\'s title does not say "{" ".join(said[:4])}"'
    return [_block("wording", "Wording", detail, 0.0)]


_BARE_LABELS = frozenset("stk stueck groesse laenge breite hoehe durchmesser".split())
#: Share of the listing's words that Amazon's title has to say, unless its own words are all covered.
_MOSTLY_COVERED = 0.7
_ALL_COVERED = 0.85


def unsaid(a: Product, b: Product) -> int:
    """How many telling words of ``a`` the title of ``b`` does not say."""
    return sum(
        weight >= 0.7 and not _said_by(word, b, strict=True) for word, weight in a.words.items()
    )


def _said_by(word: str, other: Product, *, strict: bool = False) -> bool:
    """``strict``: "Festplatte" does not say "Festplattentasche"."""
    if word in other.words or word in other.title.wording:
        return True
    if len(word) < 4:
        return False
    if len(word) >= 5 and word in other.squeezed:  # but "dove" is not said by "Andover"
        return True
    least = 0.7 * len(word) if strict else 4
    return any(
        (len(w) >= least and w in word) or fuzz.ratio(word, w, score_cutoff=80)
        for w in other.title.wording
        if len(w) >= 4
    )


def _codes(a: Product, b: Product) -> list[Check]:
    checks = []
    for name in sorted(set(a.title.codes) | set(b.title.codes)):
        va, vb = a.title.codes.get(name, frozenset()), b.title.codes.get(name, frozenset())
        label = name.capitalize()
        if va and vb:
            if va - vb and vb - va:
                checks.append(
                    _hard(
                        "variant",
                        label,
                        f"eBay {_fmt(va - vb).upper()}, Amazon {_fmt(vb - va).upper()}",
                    )
                )
            elif va == vb:
                checks.append(_support("variant", label, f"Both {_fmt(va).upper()}", 0.4))
        elif name in {"thread", "lamp base", "battery type", "paper format", "memory type"} or (
            va and name != "resolution"
        ):
            checks.append(
                _block(
                    "variant",
                    label,
                    f"{_fmt(va or vb).upper()} stated only on {'eBay' if va else 'Amazon'}",
                    -0.3,
                    # The socket of a floor lamp, or the batteries in its remote control.
                    minor=not va
                    and name in {"lamp base", "battery type"}
                    and _is_minor("power", a, b),
                )
            )
    return checks


def _editions(a: Product, b: Product) -> list[Check]:
    # "Hülle iPhone 7 Plus" is not a "Plus" itself, the seller only left out the word "for".
    only_a = a.title.editions - b.title.editions - b.title.target_tokens
    only_b = b.title.editions - a.title.editions - a.title.target_tokens
    if only_a and only_b:
        return [_hard("edition", "Model version", f"eBay {_fmt(only_a)}, Amazon {_fmt(only_b)}")]
    if only_a or only_b:
        # "Mini Mixer" may just be another word for the same thing, "iPhone 13 Mini" is not.
        minor = (only_a or only_b) <= (a.title.describing | b.title.describing)
        return [
            _block(
                "edition",
                "Model version",
                f'"{_fmt(only_a or only_b)}" stated only on {"eBay" if only_a else "Amazon"}',
                -1.2,
                minor=minor,
            )
        ]
    if a.title.editions:
        return [_support("edition", "Model version", f"Both {_fmt(a.title.editions)}", 0.3)]
    return []


def _starts_alike(accessory: Facts, other: Facts) -> bool:
    """Whether the other title names the accessory first, and not the device that it is made for."""
    things = {w for w in accessory.goods if len(w) >= 4 and w not in vocab.GENERIC}
    things -= accessory.target_tokens | accessory.brands | other.brands
    return any(canonical_token(w) in map(canonical_token, things) for w in other.goods[:3])


def _targets(a: Product, b: Product) -> list[Check]:
    """Accessories: made for the same device, and not the device itself."""
    ta, tb = a.title, b.title
    if ta.is_empty_box != tb.is_empty_box:
        return [_hard("part", "Product type", "One offer is a defective item or an empty box")]
    na = frozenset(ta.target_numbers) | ta.target_models
    nb = frozenset(tb.target_numbers) | tb.target_models
    if na and nb:
        if not na & nb:
            return [_hard("target", "Compatible with", f"eBay {_fmt(na)}, Amazon {_fmt(nb)}")]
        if na - nb and nb - na:
            return [_block("target", "Compatible with", f"eBay {_fmt(na)}, Amazon {_fmt(nb)}")]
        ea, eb = (t.target_tokens & vocab.EDITIONS for t in (ta, tb))
        if ea != eb:  # for the "iPhone 13" and for the "iPhone 13 Pro"
            detail = f"eBay {_fmt(na | ea)}, Amazon {_fmt(nb | eb)}"
            return [_block("target", "Compatible with", detail, -1.5)]
        return [_support("target", "Compatible with", f"Both {_fmt(na & nb)}", 0.3)]
    if na or nb:
        needle, accessory, other = (na, ta, tb) if na else (nb, tb, ta)
        other_main = (
            frozenset(k.upper() for k in other.numbers) | other.models | frozenset(other.numbers)
        )
        if needle & other_main and _starts_alike(accessory, other):
            # "Schutzhülle iPhone 7 Plus": the seller left out the word "for".
            stated = accessory.target_tokens & vocab.EDITIONS, other.editions
            if stated[0] != stated[1] or needle - other_main:
                mine, theirs = (needle | s for s in stated)
                detail = f"One is for {_fmt(mine)}, the other for {_fmt(theirs)}"
                return [_block("target", "Compatible with", detail, -1.5)]
            detail = f"Both {_fmt(needle & other_main)}"
            return [_support("target", "Compatible with", detail, 0.2)]
        if needle & other_main:
            return [
                _hard(
                    "part",
                    "Product type",
                    f"One is an accessory for {_fmt(needle)}, the other is the device itself",
                )
            ]
        return [
            _block(
                "target",
                "Compatible with",
                f"{_fmt(needle)} stated only on {'eBay' if na else 'Amazon'}",
            )
        ]
    if ta.is_part != tb.is_part:
        return [
            _block(
                "part",
                "Product type",
                f"Only the {'eBay' if ta.is_part else 'Amazon'} title says it is a replacement part",
                -1.5,
            )
        ]
    return []


def _inside(number: str, before: frozenset[str], codes: set[str]) -> bool:
    """ "FRITZ!Box 7590" has the number 7590, and the code "BOX7590" contains it."""
    for code in codes:
        if number == code or (len(number) >= 4 and number in code):
            return True
        for word in before:
            start = code.find(word + number) if word else -1
            if start >= 0 and not code[start + len(word) + len(number) :][:1].isdigit():
                return True
    return False


#: Grain "P80" and "P120" are the same kind of code, though one of them is as long as a model number.
_GRADE = re.compile(r"(?<=^[a-z])\d{1,4}$")


def _numbers(a: Product, b: Product) -> list[Check]:
    na, nb = (
        {n: w for n, w in x.title.numbers.items() if not (n in y.sizes and _plain_size(x, y.sizes))}
        for x, y in ((a, b), (b, a))
    )
    if not na and not nb:
        return []
    known_a = {m.lower() for m in a.title.joined | a.title.models | a.part_numbers}
    known_b = {m.lower() for m in b.title.joined | b.title.models | b.part_numbers}
    rest_a, rest_b = (
        {
            n: w
            for n, w in ours.items()
            if n not in theirs
            and not _inside(n, w, known)
            and not _is_measure(n, other)
            and not (w == {""} and n.isdigit() and int(n) in other.counts)
        }
        for ours, theirs, known, other in ((na, nb, known_b, b), (nb, na, known_a, a))
    )
    words_a, words_b = set(a.words) | {""}, set(b.words) | {""}
    for x, before_x in sorted(rest_a.items()):
        for y, before_y in sorted(rest_b.items()):
            if (before_x & before_y) - {""} or (x[0] == y[0] and x[0].isalpha()):
                word = next(iter((before_x & before_y) - {""}), "")
                return [
                    _hard(
                        "number",
                        "Series or version",
                        f"eBay {word} {x}, Amazon {word} {y}".replace("  ", " "),
                    )
                ]
    for x in sorted({*rest_a, *(m.lower() for m in a.title.models if m not in b.title.joined)}):
        for y in sorted({*rest_b, *(m.lower() for m in b.title.models if m not in a.title.joined)}):
            if _GRADE.sub("", x) == _GRADE.sub("", y) != x and _GRADE.search(y) and x != y:
                return [_block("number", "Series or version", f"eBay {x}, Amazon {y}", -1.5)]
    if rest_a:
        return [
            _block(
                "number",
                "Series or version",
                f"{_fmt(sorted(rest_a)[:3])} appears only on eBay",
                -0.5,
            )
        ]
    if named := sorted(
        n for n, before in rest_b.items() if before & (words_a - {""}) and before & words_b
    ):
        detail = f"{_fmt(named[:3])} appears only on Amazon"
        return [_block("number", "Series or version", detail, -0.5, minor=True)]
    shared = set(na) & set(nb)
    return (
        [_support("number", "Series or version", f"Both {_fmt(sorted(shared)[:3])}", 0.4)]
        if shared
        else []
    )


def _features(a: Product, b: Product) -> list[Check]:
    """How many ports, modes or drawers it has."""
    checks = []
    for name in sorted(set(a.title.features) | set(b.title.features)):
        fa, fb = a.title.features.get(name, frozenset()), b.title.features.get(name, frozenset())
        label = f"Number of {name}" if name != "magnification" else "Magnification"
        if fa and fb and not fa & fb:
            detail = f"eBay {_fmt(fa)}, Amazon {_fmt(fb)}"
            checks.append(_block("feature", label, detail, -2.0))
        elif fa and not fb and name in vocab.DECISIVE_FEATURES:
            checks.append(_block("feature", label, f"{_fmt(fa)} stated only on eBay", -0.5))
    return checks


def _versions(a: Product, b: Product) -> list[Check]:
    """The eBay page sells several versions, and nothing says which one the search is for."""
    if a.versions is None:
        return []
    choices = [c for c in a.versions if c]
    # The picture shows the colour of the version that eBay puts first.
    minor = bool(choices) and all(vocab.IS_LOOK.search(c) for c in choices)
    detail = f"The eBay offer lets the buyer choose{': ' + ', '.join(choices) if choices else ' a version'}"
    return [_block("versions", "Versions", detail, -0.3, minor=minor)]


def _bundle(a: Product, b: Product) -> list[Check]:
    if a.title.is_bundle == b.title.is_bundle:
        return []
    where = "eBay" if a.title.is_bundle else "Amazon"
    return [
        _block(
            "bundle_ebay" if a.title.is_bundle else "bundle",
            "Scope of delivery",
            f"Extra items are mentioned only on {where}",
            -0.4,
        )
    ]


# --- title -----------------------------------------------------------------------------------------
def title_similarity(a: Product, b: Product) -> tuple[float, float, float]:
    """Overall similarity, share of the shorter title found in the longer one, and the reverse. All 0..1."""
    wa, wb = a.words, b.words
    total_a, total_b = sum(wa.values()), sum(wb.values())
    if not total_a or not total_b:
        return 0.0, 0.0, 0.0
    matched_a = matched_b = 0.0
    rest_a, rest_b = [], []
    for word, weight in wa.items():
        if word in wb:
            matched_a += weight
        else:
            rest_a.append((word, weight))
    for word, weight in wb.items():
        if word in wa:
            matched_b += weight
        else:
            rest_b.append((word, weight))
    matched_a += _fuzzy_weight(rest_a, rest_b, b.squeezed)
    matched_b += _fuzzy_weight(rest_b, rest_a, a.squeezed)
    cover_a, cover_b = matched_a / total_a, matched_b / total_b
    shorter, longer = (cover_a, cover_b) if total_a <= total_b else (cover_b, cover_a)
    dice = (matched_a + matched_b) / (total_a + total_b)
    score = 0.7 * shorter + 0.3 * dice
    if min(len(wa), len(wb)) < 3:  # two words in common say little
        score *= 0.8
    return min(1.0, score), min(1.0, shorter), min(1.0, longer)


def _fuzzy_weight(
    words: list[tuple[str, float]], others: list[tuple[str, float]], squeezed: str
) -> float:
    total = 0.0
    for word, weight in words:
        if len(word) >= 5 and word in squeezed:  # "edelstahltopf" in "edelstahl topf"
            total += weight
            continue
        best = 0.0
        if len(word) >= 4:
            for other, _ in others:
                if len(other) >= 4 and (other in word or word in other):
                    best = max(best, 0.7)
                elif fuzz.ratio(word, other, score_cutoff=86):
                    best = max(best, 0.9)
        total += weight * best
    return total


def _title(a: Product, b: Product) -> list[Check]:
    score, coverage, _ = title_similarity(a, b)
    verdict = Verdict.SUPPORT if score >= 0.6 else Verdict.NEUTRAL
    return [
        Check(
            "title",
            "Title",
            f"{score:.0%} similar, {coverage:.0%} of the shorter title is found in the other",
            verdict,
            Level.INFO,
            round(score, 3),
            max(-4.0, (score - 0.5) * 8),
        )
    ]
