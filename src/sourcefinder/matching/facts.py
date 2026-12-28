# ruff: noqa: E501
"""Everything known about one listing or candidate, in comparable form."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from ..models import ONE_VERSION, VERSIONS, Candidate, Listing
from . import codes, vocab
from .text import UNIT_WORDS, Dims, Facts, content_tokens, fold, normalize_size, parse

# Attribute names on eBay and Amazon, folded.
_COLOR_KEYS = re.compile(
    r"^(farbe|color|colour|hauptfarbe|main colou?r|rahmenfarbe|gehaeusefarbe|farbton)$"
)
_SIZE_KEYS = re.compile(r"^(eu-?|konfektions|eu-schuh|schuh)?(groesse|size)( \(.*\))?$")
_MATERIAL_KEYS = re.compile(r"material|stoffart|obermaterial")
_FLAVOR_KEYS = re.compile(r"geschmack|flavou?r|duft|scent|aroma")
_GENDER_KEYS = re.compile(r"^(abteilung|geschlecht|zielgruppe|department|gender)$")
_SIDE_KEYS = re.compile(r"^(einbauposition|seite|position|side|placement on vehicle)$")
_QUANTITY_KEYS = re.compile(
    r"^(anzahl der einheiten|anzahl einheiten|stueckzahl|packungsgroesse|anzahl in packung|anzahl pro packung|"
    r"stueck pro packung|number of items|unit count|item package quantity|menge pro packung|anzahl|number in pack|units per pack)$"
)
#: "10", "10.0 Stück", "10,00 stück", but not "400.0 Milliliter", which Amazon has in the same field.
_COUNT = re.compile(
    r"(\d{1,4})(?:[.,]0+)?(?:\s?(?:stk\.?|stueck|count|counts|pcs|pieces|piece|einheit|einheiten|unit|units|"
    r"artikel|paar|er[- ]?pack|packung|packungen|pack|packs|set|sets|rollen|kapseln|tabletten|beutel|blatt))?"
)
_MEASURE_KEYS = re.compile(
    r"laenge|length|gewicht|weight|volumen|volume|fuellmenge|inhalt|kapazitaet|capacity|speicher|storage|"
    r"leistung|wattage|watt|spannung|voltage|bildschirmdiagonale|screen size|displaygroesse"
)
_NOT_PRODUCT_MEASURE = re.compile(
    r"verpackung|package|versand|shipping|paket|arbeitsspeicher|ram|max|min|tragkraft|belast"
)


@dataclass(frozen=True)
class Product:
    """Comparable facts of a listing or a candidate."""

    title: Facts
    words: dict[str, float]  # canonical title words -> weight in the text comparison
    squeezed: str  # title letters without separators, to find split compounds
    gtins: frozenset[str] = frozenset()
    gtins_from_search: bool = False
    brand: str | None = None
    part_numbers: frozenset[str] = frozenset()  # from the MPN and model fields
    counts: frozenset[int] = frozenset()
    counts_weak: bool = False  # only a field says so, and it says 1
    sizes: frozenset[str] = frozenset()
    colors: frozenset[str] = frozenset()
    color_text: str = ""  # a colour name outside the vocabulary, e.g. "midnight"
    color_options: bool = False  # the offer lists several colours to choose from
    materials: frozenset[str] = frozenset()
    flavors: frozenset[str] = frozenset()
    axes: dict[str, frozenset[str]] = field(default_factory=dict)
    soft_measures: dict[str, frozenset[float]] = field(default_factory=dict)  # from attributes
    soft_dims: tuple[Dims, ...] = ()
    cut: bool = False  # the title ends in "..."
    versions: tuple[str, ...] | None = None  # what the buyer can choose; None if there is no choice
    #: Its own page offers no other version.
    one_version: bool = False


#: Sources whose ``gtins`` hold the code that was searched for, not codes from the product data.
_CODE_SEARCHES = {"amazon_search"}
_AMAZON_SUFFIX = re.compile(r"\s*[:|\-–]\s*amazon\.(de|com)\b.*$", re.IGNORECASE)
_AMAZON_PREFIX = re.compile(r"^\s*amazon\.(de|com)\s*[:|]\s*", re.IGNORECASE)


def clean_title(title: str) -> str:
    """Without the shop name that search engines leave in page titles."""
    return _AMAZON_SUFFIX.sub("", _AMAZON_PREFIX.sub("", title or "")).strip()


def describe(item: Listing | Candidate) -> Product:
    text = clean_title(item.title)
    cut = text.endswith(("...", "…"))
    title = parse(text.rstrip(". …"))
    attributes = {
        fold(k): str(v) for k, v in (item.attributes or {}).items() if not codes.is_placeholder(v)
    }
    brand = codes.normalize_brand(item.brand) or codes.normalize_brand(
        attributes.get("marke") or attributes.get("brand")
    )
    brand_words = set(fold(brand).split()) if brand else set()

    counts, weak = _counts(item, title, attributes)
    colors, color_text, options = _colors(item, title, attributes, brand_words)
    size_text = item.size or next((v for k, v in attributes.items() if _SIZE_KEYS.match(k)), "")
    size_facts = parse(size_text)
    axes = dict(title.axes)
    for key, value in attributes.items():
        if _GENDER_KEYS.match(key) or _SIDE_KEYS.match(key):
            for axis, sides in parse(value).axes.items():
                axes.setdefault(axis, sides)
        elif _COLOR_KEYS.match(key) and (shade := parse(value).axes.get("shade")):
            axes.setdefault("shade", shade)
    if item.color and (shade := parse(item.color).axes.get("shade")):
        axes.setdefault("shade", shade)

    soft: dict[str, set[float]] = {}
    soft_dims = list(size_facts.dims) + list(parse(item.dimensions or "").dims)
    for kind, values in size_facts.measures.items():
        soft.setdefault(kind, set()).update(values)
    for key, value in attributes.items():
        if _MEASURE_KEYS.search(key) and not _NOT_PRODUCT_MEASURE.search(key):
            for kind, values in parse(value).measures.items():
                soft.setdefault(kind, set()).update(values)

    return Product(
        title=title,
        words=_weighted_words(title.folded),
        squeezed=re.sub(r"[^a-z]", "", title.folded),
        gtins=codes.collect_gtins(item.gtins, attributes),
        gtins_from_search=getattr(item, "source", "") in _CODE_SEARCHES,
        brand=fold(brand) if brand else None,
        part_numbers=frozenset(
            c
            for v in (
                item.mpn,
                item.model,
                attributes.get("herstellernummer"),
                attributes.get("modell"),
                attributes.get("mpn"),
                attributes.get("model number"),
                attributes.get("modellnummer"),
            )
            if (c := codes.normalize_part_number(v))
        ),
        counts=counts,
        counts_weak=weak,
        sizes=frozenset(normalize_size(size_text)) | title.sizes,
        colors=colors,
        color_text=color_text,
        color_options=options,
        materials=_facet(title.materials, attributes, _MATERIAL_KEYS, "materials"),
        flavors=_facet(title.flavors, attributes, _FLAVOR_KEYS, "flavors"),
        axes=axes,
        soft_measures={k: frozenset(v) for k, v in soft.items()},
        soft_dims=tuple(soft_dims),
        cut=cut,
        versions=_versions(item, attributes.get(fold(VERSIONS))),
        one_version=attributes.get(fold(VERSIONS)) == ONE_VERSION,
    )


def _versions(item: Listing | Candidate, text: str | None) -> tuple[str, ...] | None:
    if isinstance(item, Listing) and item.variation_id is not None and not item.enriched:
        return ()  # one of several, and its own page would tell which
    if not text or text == ONE_VERSION:
        return None
    return tuple(c for part in text.split(",") if (c := fold(part)) and c != "ja")


def _counts(
    item: Listing | Candidate, title: Facts, attributes: Mapping[str, str]
) -> tuple[frozenset[int], bool]:
    stated = {item.quantity} if item.quantity and item.quantity > 0 else set()
    for key, value in attributes.items():
        if _QUANTITY_KEYS.match(key) and (number := _COUNT.fullmatch(fold(value))):
            stated.add(int(number.group(1)))
    stated.discard(0)
    if title.counts:
        # A field that says 1 is usually just a default. Any other disagreement stays visible.
        return title.counts | {s for s in stated if s > 1}, False
    if stated - {1}:
        return frozenset(stated - {1}), False
    return frozenset(stated), bool(stated)


def _colors(
    item: Listing | Candidate, title: Facts, attributes: Mapping[str, str], brand_words: set[str]
) -> tuple[frozenset[str], str, bool]:
    text = item.color or next((v for k, v in attributes.items() if _COLOR_KEYS.match(k)), "")
    if text and not codes.is_placeholder(text):
        folded = fold(text)
        found = parse(text).colors
        options = len(re.split(r"\s?[,;/|]\s?", folded)) >= 3
        if found == {"multicolor"} and title.colors:
            found = title.colors  # sellers also use it for "several colours available"
        if found:
            return found, "", options
        return frozenset(), re.sub(r"[^a-z ]", " ", folded).strip(), options
    from_brand = {vocab.COLORS[w] for w in brand_words if w in vocab.COLORS}
    return title.colors - from_brand, "", len(title.colors) >= 3


def _facet(
    from_title: frozenset[str], attributes: Mapping[str, str], keys: re.Pattern[str], name: str
) -> frozenset[str]:
    if from_title:
        return from_title
    found: set[str] = set()
    for key, value in attributes.items():
        if keys.search(key):
            found |= getattr(parse(value), name)
    return frozenset(found)


def _weighted_words(folded: str) -> dict[str, float]:
    """Words of the title with their weight. Numbers are compared separately, as facts."""
    weights: dict[str, float] = {}
    for word in content_tokens(folded):
        if len(word) < 2 or word in UNIT_WORDS or any(c.isdigit() for c in word):
            continue
        canonical = vocab.SYNONYMS.get(word, word)
        if word in vocab.GENERIC:
            weight = 0.3
        elif word in vocab.COLORS or word in vocab.MATERIALS:
            canonical = vocab.COLORS.get(word) or vocab.MATERIALS[word]
            weight = 0.6
        else:
            weight = 1.0 if len(word) > 3 else 0.7
        weights[canonical] = max(weight, weights.get(canonical, 0))
    return weights
