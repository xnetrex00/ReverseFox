"""Demo mode: an invented store, an invented Amazon catalogue and invented pictures.

Nothing here touches the network and nothing here is real. Brands, products, GTINs (GS1 prefix
952, reserved for examples) and ASINs (``BDEMO.....``) are made up, so results from demo mode
say nothing about accuracy on real stores.

The catalogue is a pure function of the listing number. Any size works without building it in
memory, a rerun gives the same data, and the correct answer is known (``demo_truth``).

Each block of 20 listings contains the same cases (see ``CASES``): 15 have a counterpart on the
demo Amazon and 5 do not. Two listings per block belong to one variation listing, and one is a
second offer for a product already in the block.

By default the data looks like that of a real scan: listings as on a saved shop page (title,
price, picture) and search results with a title and a text snippet. ``rich=True`` adds what CSV
files and other sources can deliver: EANs, attributes and pictures of the Amazon products.
"""

from __future__ import annotations

import asyncio
import io
import math
import os
import re
import zlib
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from random import Random

from ..interfaces import (
    CAP_IDENTIFIER,
    CAP_IMAGE,
    CAP_KEYWORD,
    InvalidResponse,
    SellerNotFound,
)
from ..models import Candidate, DataPolicy, Listing, Partition, PartitionStatus, Usage

DEFAULT_LISTINGS = 240
MAX_LISTINGS = 300_000
PAGE_SIZE = 200
#: Mirrors the result limit of the Browse API, so large demo stores are partitioned too.
PARTITION_SIZE = 10_000

# ------------------------------------------------------------------------------- vocabulary

_BRANDS = (
    "Nordwick", "Hallbrix", "Kestrova", "Lumetta", "Veranox", "Ostfjell",
    "Brimholt", "Zentaro", "Aquilor", "Fennmark", "Quarzin", "Tolvane",
)  # fmt: skip

#: German name, English name, RGB
_COLORS = (
    ("Schwarz", "Black", (38, 38, 42)),
    ("Rot", "Red", (196, 40, 44)),
    ("Blau", "Blue", (36, 84, 186)),
    ("Grün", "Green", (46, 138, 74)),
    ("Grau", "Grey", (128, 132, 138)),
    ("Orange", "Orange", (232, 126, 30)),
)
_NEUTRAL_COLOR = (90, 104, 128)


@dataclass(frozen=True, slots=True)
class _Template:
    code: str
    noun_de: str
    noun_en: str
    category: str
    category_id: str
    #: Which attribute tells the variants apart: "color", "size", "capacity" or "pack".
    axis: str
    options: tuple[str, ...]
    #: Attribute name and possible values that are fixed per product.
    spec_name: str
    specs: tuple[str, ...]
    silhouette: int


_COLOR_NAMES = tuple(c[0] for c in _COLORS[:4])

_TEMPLATES = (
    _Template("TB", "Thermobecher", "Travel Mug", "Küche & Haushalt", "20625", "color",
              _COLOR_NAMES, "Fassungsvermögen", ("350 ml", "450 ml", "500 ml"), 0),
    _Template("BL", "Bluetooth Lautsprecher", "Bluetooth Speaker", "Elektronik", "111694",
              "color", _COLOR_NAMES, "Leistung", ("10 W", "20 W", "30 W"), 1),
    _Template("RS", "Kinder Rucksack", "Kids Backpack", "Koffer & Rucksäcke", "57917", "color",
              _COLOR_NAMES, "Volumen", ("8 l", "12 l", "16 l"), 2),
    _Template("BP", "Bratpfanne", "Frying Pan", "Küche & Haushalt", "20636", "size",
              ("20 cm", "24 cm", "28 cm", "32 cm"), "Material", ("Aluminium", "Edelstahl"), 3),
    _Template("HB", "Hundebett", "Dog Bed", "Haustier", "20744", "size",
              ("S", "M", "L", "XL"), "Material", ("Plüsch", "Cord", "Leinen"), 4),
    _Template("SK", "Spannbettlaken", "Fitted Sheet", "Bettwäsche", "20460", "size",
              ("90x200 cm", "140x200 cm", "160x200 cm", "180x200 cm"),
              "Material", ("Baumwolle", "Mikrofaser"), 5),
    _Template("PB", "Powerbank", "Power Bank", "Elektronik", "20357", "capacity",
              ("5000 mAh", "10000 mAh", "20000 mAh"), "Leistung", ("18 W", "22 W", "65 W"), 1),
    _Template("GK", "Gießkanne", "Watering Can", "Garten", "181003", "capacity",
              ("5 l", "10 l", "14 l"), "Material", ("Kunststoff", "Zink"), 0),
    _Template("MB", "Müllbeutel", "Bin Bags", "Haushalt", "20608", "pack",
              ("10", "20", "50"), "Fassungsvermögen", ("35 l", "60 l", "120 l"), 2),
    _Template("KB", "Kabelbinder", "Cable Ties", "Baumarkt", "46413", "pack",
              ("50", "100", "200"), "Länge", ("100 mm", "200 mm", "300 mm"), 5),
    _Template("LG", "LED Lampe E27", "LED Bulb E27", "Beleuchtung", "20706", "pack",
              ("2", "4", "10"), "Leistung", ("5 W", "9 W", "13 W"), 3),
)  # fmt: skip


def _by_axis(axis: str) -> tuple[int, ...]:
    return tuple(i for i, t in enumerate(_TEMPLATES) if t.axis == axis)


# ------------------------------------------------------------------------------- the cases

_PRODUCTS_PER_BLOCK = 18
_SUCCESSOR = 7  # variant number of the "next generation" product


@dataclass(frozen=True, slots=True)
class DemoCase:
    """What one of the 20 listings of a block is there to test."""

    name: str
    #: Number of the product within the block.
    slot: int
    #: Variant the listing sells.
    variant: int
    #: "yes", "other_variants", "successor" or "no": what the demo Amazon has.
    on_amazon: str = "yes"
    #: "own", "none", "junk" or "foreign": what the seller entered as EAN.
    gtin: str = "own"
    has_mpn: bool = True


CASES: tuple[DemoCase, ...] = (
    *(DemoCase("identifier", slot, 0) for slot in range(6)),
    DemoCase("variation", 6, 0),
    DemoCase("variation", 6, 1),
    DemoCase("mpn_only", 7, 0, gtin="none"),
    DemoCase("mpn_junk_gtin", 8, 1, gtin="junk"),
    DemoCase("mpn_only", 9, 0, gtin="none"),
    DemoCase("title_only", 10, 0, gtin="none", has_mpn=False),
    DemoCase("title_only", 11, 1, gtin="none", has_mpn=False),
    DemoCase("duplicate", 0, 0),
    DemoCase("pack_conflict", 12, 1, on_amazon="other_variants", gtin="none"),
    DemoCase("size_conflict", 13, 1, on_amazon="other_variants", gtin="none"),
    DemoCase("not_on_amazon", 14, 0, on_amazon="no", gtin="none"),
    DemoCase("not_on_amazon", 15, 0, on_amazon="no"),
    DemoCase("foreign_gtin", 16, 0, gtin="foreign"),
    DemoCase("model_conflict", 17, 0, on_amazon="successor", gtin="none"),
)
_BLOCK = len(CASES)
_SLOT_AVAILABILITY = {c.slot: (c.on_amazon, c.variant) for c in CASES}
_SLOT_AXIS = {6: "color", 12: "pack", 13: "size"}

# ------------------------------------------------------------------------------- the products

_CONSONANTS = "bdfgklmnprstvz"
_VOWELS = "aeiou"
_WORDS = (len(_CONSONANTS) * len(_VOWELS)) ** 3
_MIX, _SHIFT = 120_011, 7_919
_UNMIX = pow(_MIX, -1, _WORDS)


def _series_name(product: int) -> str:
    """A pronounceable word that is unique per product and can be read back."""
    n = (product * _MIX + _SHIFT) % _WORDS
    word = ""
    for _ in range(3):
        n, syllable = divmod(n, 70)
        word += _CONSONANTS[syllable // 5] + _VOWELS[syllable % 5]
    return word.capitalize()


def _product_from_series(word: str) -> int | None:
    word = word.lower()
    if len(word) != 6:
        return None
    n = 0
    for i in (4, 2, 0):
        c, v = _CONSONANTS.find(word[i]), _VOWELS.find(word[i + 1])
        if c < 0 or v < 0:
            return None
        n = n * 70 + c * 5 + v
    product = (n - _SHIFT) * _UNMIX % _WORDS
    return product if product < _PRODUCT_COUNT else None


_PRODUCT_COUNT = (MAX_LISTINGS // _BLOCK + 8) * _PRODUCTS_PER_BLOCK
assert _PRODUCT_COUNT <= _WORDS


@dataclass(frozen=True, slots=True)
class _Product:
    number: int
    template: _Template
    brand: str
    series: str
    generation: int
    spec: str
    #: Colour of products whose variants differ in something else.
    base_color: int
    price: float

    @property
    def mpn(self) -> str:
        return f"{self.template.code}{self.number:06d}"

    @property
    def model(self) -> str:
        return f"{self.series} {self.generation}"


@lru_cache(maxsize=4096)
def _product(number: int) -> _Product:
    block, slot = divmod(number, _PRODUCTS_PER_BLOCK)
    axis = _SLOT_AXIS.get(slot)
    pool = _by_axis(axis) if axis else tuple(range(len(_TEMPLATES)))
    template = _TEMPLATES[pool[(block + slot) % len(pool)]]
    rng = Random(number * 7919 + 13)
    return _Product(
        number=number,
        template=template,
        brand=rng.choice(_BRANDS),
        series=_series_name(number),
        generation=rng.randint(1, 8),
        spec=rng.choice(template.specs),
        base_color=rng.randrange(len(_COLORS)),
        price=round(rng.uniform(6, 90), 2),
    )


def _gtin13(product: int, variant: int) -> str:
    body = f"952{product * 8 + variant:09d}"
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(body))
    return body + str((10 - total % 10) % 10)


def _key_from_gtin(code: str) -> tuple[int, int] | None:
    code = code.lstrip("0")
    if len(code) != 13 or not code.isdigit() or not code.startswith("952"):
        return None
    product, variant = divmod(int(code[3:12]), 8)
    return (product, variant) if _gtin13(product, variant) == code else None


_BASE36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _asin(product: int, variant: int) -> str:
    n, digits = product * 8 + variant, ""
    for _ in range(5):
        n, d = divmod(n, 36)
        digits = _BASE36[d] + digits
    return "BDEMO" + digits


def _variants_on_amazon(product: int) -> tuple[int, ...]:
    if not 0 <= product < _PRODUCT_COUNT:
        return ()
    p = _product(product)
    every = tuple(range(len(p.template.options)))
    availability, wanted = _SLOT_AVAILABILITY[product % _PRODUCTS_PER_BLOCK]
    if availability == "yes":
        return every
    if availability == "other_variants":
        return tuple(v for v in every if v != wanted)
    if availability == "successor":
        return (_SUCCESSOR,)
    return ()


def _variant_fields(p: _Product, variant: int) -> dict[str, str | int | None]:
    """color, size, capacity and pack of a variant, German."""
    option = p.template.options[0 if variant == _SUCCESSOR else variant]
    fields: dict[str, str | int | None] = {
        "color": _COLORS[p.base_color][0],
        "size": None,
        "capacity": None,
        "pack": 1,
    }
    fields[p.template.axis] = int(option) if p.template.axis == "pack" else option
    return fields


def _color_index(p: _Product, variant: int) -> int:
    if p.template.axis == "color":
        return 0 if variant == _SUCCESSOR else variant
    return p.base_color


# ------------------------------------------------------------------------------- listings


@dataclass(frozen=True, slots=True)
class _Store:
    ref: str
    count: int
    #: Tells the listings of different demo stores apart. 0 for the plain "demo:<n>".
    salt: int

    @property
    def first(self) -> int:
        """Named stores start at different blocks, so they share most of their products."""
        return (self.salt % 5) * _BLOCK


_STORE_REF = re.compile(r"demo(?::(\d+))?(?::([\w.\-]+))?", re.IGNORECASE)


def _parse_store(text: str) -> _Store:
    text = text.strip()
    found = _STORE_REF.fullmatch(text)
    if found:
        count = int(found[1]) if found[1] else DEFAULT_LISTINGS
        label = found[2] or ""
    else:
        words = re.findall(r"[\w.\-]+", re.sub(r"[?#].*", "", text))
        count, label = DEFAULT_LISTINGS, words[-1] if words else ""
    if not 0 < count <= MAX_LISTINGS:
        raise SellerNotFound(f"A demo store has 1 to {MAX_LISTINGS} listings")
    ref = f"demo:{count}" + (f":{label}" if label else "")
    salt = (zlib.crc32(label.lower().encode()) & 0xFFFF or 1) if label else 0
    return _Store(ref, count, salt)


_LISTING_ID = re.compile(r"demo-([0-9a-f]{4})-(\d+)")


def _locate(listing_id: str) -> tuple[int, DemoCase, int]:
    """Listing id -> number in the catalogue, its case, and its product number."""
    found = _LISTING_ID.fullmatch(listing_id)
    if not found:
        raise KeyError(f"Not a demo listing: {listing_id!r}")
    number = int(found[2])
    block, position = divmod(number, _BLOCK)
    case = CASES[position]
    return number, case, block * _PRODUCTS_PER_BLOCK + case.slot


def demo_truth(listing_id: str) -> str | None:
    """The ASIN of the listing's product on the demo Amazon, or None if it is not there."""
    _, case, product = _locate(listing_id)
    return _asin(product, case.variant) if case.on_amazon == "yes" else None


def demo_case(listing_id: str) -> DemoCase:
    return _locate(listing_id)[1]


_NOISE = ("NEU", "NEU & OVP", "TOP", "Blitzversand", "✅ Händler", "WOW", "Original")
#: How the seller's picture differs from the one on Amazon.
_PICTURE_STYLES = ("same", "resized", "cropped", "background", "tilted")


def _ebay_title(p: _Product, case: DemoCase, rng: Random) -> str:
    v = _variant_fields(p, case.variant)
    english = rng.random() < 0.15
    noun = p.template.noun_en if english else p.template.noun_de
    german_color, english_color, _ = _COLORS[_color_index(p, case.variant)]
    parts = [p.brand, p.model, noun, p.spec]
    if rng.random() < 0.35:
        parts = [noun, p.brand, p.model, p.spec]
    if case.has_mpn and (case.gtin != "own" or rng.random() < 0.3):
        parts.append(p.mpn)
    parts += [str(x) for x in (v["size"], v["capacity"]) if x]
    pack = v["pack"]
    if isinstance(pack, int) and pack > 1:
        german = (f"{pack} Stück", f"{pack}er Pack", f"{pack}x")
        parts.append(f"{pack} Pack" if english else rng.choice(german))
    parts.append(english_color if english else german_color)
    if rng.random() < 0.7:
        parts.append(rng.choice(_NOISE))
    if rng.random() < 0.15:
        parts.insert(0, rng.choice(_NOISE))
    return " ".join(parts)[:80].rstrip()


def _listing(store: _Store, number: int, *, details: bool) -> Listing:
    listing_id = f"demo-{store.salt:04x}-{number}"
    _, case, product = _locate(listing_id)
    p = _product(product)
    rng = Random(number * 104_729 + store.salt)
    title = _ebay_title(p, case, rng)
    style = rng.choice(_PICTURE_STYLES)
    price = round(p.price * rng.uniform(1.05, 1.5), 2)
    # Both offers of a variation listing lead to the same eBay page.
    page = number - 1 if case.name == "variation" and case.variant else number
    listing = Listing(
        listing_id=listing_id,
        seller=store.ref,
        title=title,
        url=f"https://demo.invalid/itm/{store.salt:04x}{page}",
        image_urls=(f"demo://ebay/{product}/{case.variant}/{style}/0.jpg",),
        variation_id=str(case.variant) if case.name == "variation" else None,
        category_id=p.template.category_id,
        category=p.template.category,
        price=price,
        currency="EUR",
    )
    return _with_details(listing) if details else listing


def _with_details(listing: Listing) -> Listing:
    """What the seller filled in: everything the search results do not contain."""
    number, case, product = _locate(listing.listing_id)
    p = _product(product)
    v = _variant_fields(p, case.variant)
    gtins: tuple[str, ...] = ()
    if case.gtin == "own":
        gtins = (_gtin13(product, case.variant),)
    elif case.gtin == "junk":
        gtins = ("Nicht zutreffend",)
    elif case.gtin == "foreign":
        # The seller copied the EAN of another product of this block.
        gtins = (_gtin13(product - case.slot + 1, 0),)
    attributes = {"Marke": p.brand, "Produktart": p.template.noun_de, p.template.spec_name: p.spec}
    if case.has_mpn:
        attributes["Herstellernummer"] = p.mpn
        attributes["Modell"] = p.model
    attributes["Farbe"] = str(v["color"])
    if v["size"]:
        attributes["Größe"] = str(v["size"])
    if v["capacity"]:
        attributes["Kapazität"] = str(v["capacity"])
    pack = v["pack"] if isinstance(v["pack"], int) else 1
    if pack > 1:
        attributes["Anzahl der Einheiten"] = str(pack)
    first = listing.image_urls[0] if listing.image_urls else ""
    images = (first, first.replace("/0.jpg", "/1.jpg")) if number % 3 == 0 else listing.image_urls
    return replace(
        listing,
        image_urls=images,
        gtins=gtins,
        brand=p.brand,
        mpn=p.mpn if case.has_mpn else None,
        model=p.model if case.has_mpn else None,
        description=f"{p.template.noun_de} {p.model} von {p.brand}. Demo-Artikel, frei erfunden.",
        attributes=attributes,
        color=str(v["color"]),
        size=str(v["size"]) if v["size"] else None,
        quantity=pack if p.template.axis == "pack" else None,
        enriched=True,
    )


def _candidate(product: int, variant: int, source: str) -> Candidate:
    p = _product(product)
    v = _variant_fields(p, variant)
    successor = variant == _SUCCESSOR
    model = f"{p.series} {p.generation + 1}" if successor else p.model
    mpn = f"{p.template.code}9{p.number:06d}" if successor else p.mpn
    pack = v["pack"] if isinstance(v["pack"], int) else 1
    details = [p.spec, *(str(x) for x in (v["size"], v["capacity"], v["color"]) if x)]
    if pack > 1:
        details.append(f"{pack} Stück")
    attributes = {"Produktart": p.template.noun_de, p.template.spec_name: p.spec}
    if v["capacity"]:
        attributes["Kapazität"] = str(v["capacity"])
    return Candidate(
        asin=_asin(product, variant),
        title=f"{p.brand} {model} {p.template.noun_de}, {', '.join(details)}",
        image_urls=tuple(f"demo://amazon/{product}/{variant}/{view}.jpg" for view in (0, 1)),
        gtins=(_gtin13(product, variant),),
        brand=p.brand,
        mpn=mpn,
        model=model,
        attributes=attributes,
        color=str(v["color"]),
        size=str(v["size"]) if v["size"] else None,
        quantity=pack if p.template.axis == "pack" else None,
        category=p.template.category,
        parent_asin=None if successor else _asin(product, 6),
        source=source,
    )


def _as_search_result(c: Candidate) -> Candidate:
    """What a web search shows of a product: its page title and some text of the page."""
    title = c.title
    if len(title) > 60 and int(c.asin[-4:], 36) % 5 == 0:
        title = title[:57].rsplit(" ", 1)[0] + " ..."
    facts = {"Marke": c.brand, "Modellnummer": c.mpn, "Farbe": c.color, "Größe": c.size}
    if c.quantity:
        facts["Anzahl der Artikel"] = str(c.quantity)
    content = ". ".join(f"{name}: {value}" for name, value in facts.items() if value)
    return Candidate(asin=c.asin, title=title, attributes={"content": content}, source=c.source)


def _lookalikes(template: _Template, near: int, count: int) -> list[tuple[int, int]]:
    """Other products of the same kind, all of them on the demo Amazon."""
    kinds = len(_TEMPLATES)
    kind = _TEMPLATES.index(template)
    groups = _PRODUCT_COUNT // _PRODUCTS_PER_BLOCK // kinds
    group = near // _PRODUCTS_PER_BLOCK // kinds
    found: list[tuple[int, int]] = []
    for i in range(6 * groups):
        slot = i % 6
        block = (kind - slot) % kinds + kinds * ((group + i // 6) % groups)
        number = block * _PRODUCTS_PER_BLOCK + slot
        if number != near:
            found.append((number, 0))
        if len(found) >= count:
            break
    return found


# ------------------------------------------------------------------------------- providers


def _delay() -> float:
    """Seconds per demo request, to watch a scan progress. None by default."""
    try:
        return max(0.0, float(os.environ.get("SOURCEFINDER_DEMO_DELAY", "0")))
    except ValueError:
        return 0.0


class DemoListingProvider:
    """Synthetic store. ``demo:<n>`` has n listings; any other text a store of default size."""

    name = "demo_listings"
    enrich_batch_size = 20
    concurrency = 4

    def __init__(self, delay: float | None = None, *, rich: bool = False) -> None:
        self._delay = _delay() if delay is None else delay
        self._rich = rich
        self._requests = 0

    async def _request(self) -> None:
        self._requests += 1
        await asyncio.sleep(self._delay)

    async def resolve_seller(self, text: str) -> str:
        return _parse_store(text).ref

    async def discover(
        self, seller: str, resume: Sequence[Partition] = ()
    ) -> AsyncIterator[tuple[list[Listing], Partition]]:
        store = _parse_store(seller)
        stored = {p.key: p for p in resume}
        parent = None
        if store.count > PARTITION_SIZE:
            parent = "all"
            if parent not in stored:
                yield (
                    [],
                    Partition(
                        parent, PartitionStatus.SPLIT, store.count, detail="Demo: over 10,000"
                    ),
                )
        for start in range(0, store.count, PARTITION_SIZE):
            stop = min(start + PARTITION_SIZE, store.count)
            key = f"{start + 1}-{stop}"
            part = stored.get(key) or Partition(key, expected=stop - start, parent=parent)
            if part.status in (
                PartitionStatus.COMPLETE,
                PartitionStatus.TRUNCATED,
                PartitionStatus.SPLIT,
            ):
                continue
            position = int(part.cursor or start)
            while position < stop:
                await self._request()
                end = min(position + PAGE_SIZE, stop)
                numbers = list(range(store.first + position, store.first + end))
                if position == start and start:
                    # Real partitions overlap a little, so the engine has to deduplicate.
                    numbers.insert(0, numbers[0] - 1)
                position = end
                part = replace(
                    part,
                    status=PartitionStatus.COMPLETE if end == stop else PartitionStatus.PENDING,
                    retrieved=end - start,
                    cursor=str(end),
                )
                yield [_listing(store, n, details=False) for n in numbers], part

    async def enrich(self, listings: Sequence[Listing]) -> list[Listing]:
        if not self._rich:
            return list(listings)
        await self._request()
        try:
            return [_with_details(item) for item in listings]
        except KeyError as exc:
            raise InvalidResponse(str(exc)) from exc

    def usage(self) -> Usage:
        return Usage(self.name, requests=self._requests)

    def policy(self) -> DataPolicy:
        return DataPolicy()

    async def aclose(self) -> None:
        return None


_TOKEN = re.compile(r"[^\W_]+")
_MPN = re.compile(r"([A-Z]{2})(9?)(\d{6})")


class DemoCandidateProvider:
    """Synthetic Amazon catalogue that answers codes, keywords and demo pictures."""

    name = "demo_amazon"
    identifier_batch_size = 100
    concurrency = 4

    def __init__(self, delay: float | None = None, *, rich: bool = False) -> None:
        self.capabilities = frozenset(
            {CAP_IDENTIFIER, CAP_KEYWORD, CAP_IMAGE} if rich else {CAP_KEYWORD}
        )
        self._delay = _delay() if delay is None else delay
        self._rich = rich
        self._requests = 0
        self._tokens = 0

    async def _request(self, tokens: int) -> None:
        self._requests += 1
        self._tokens += tokens
        await asyncio.sleep(self._delay)

    async def by_identifiers(self, codes: Sequence[str]) -> list[Candidate]:
        await self._request(len(codes))
        found = []
        for code in dict.fromkeys(codes):
            key = _key_from_gtin(code)
            if key and key[1] in _variants_on_amazon(key[0]):
                found.append(_candidate(*key, self.name))
        return found

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]:
        await self._request(1)
        tokens = _TOKEN.findall(query)
        near = next((n for t in tokens if (n := self._product_named(t)) is not None), None)
        if near is None:
            words = {t.lower() for t in tokens}
            template = next(
                (t for t in _TEMPLATES if words & set(f"{t.noun_de} {t.noun_en}".lower().split())),
                None,
            )
            if template is None:
                return []
            near, own = zlib.crc32(query.encode()) % _PRODUCT_COUNT, []
        else:
            template = _product(near).template
            own = [(near, v) for v in _variants_on_amazon(near)]
        others = _lookalikes(template, near, 4)
        # The right product is usually, but not always, the first result.
        ranked = others[:1] + own + others[1:] if near % 4 == 0 else own + others
        found = [_candidate(*key, self.name) for key in ranked[: max(0, limit)]]
        return found if self._rich else [_as_search_result(c) for c in found]

    @staticmethod
    def _product_named(token: str) -> int | None:
        found = _MPN.fullmatch(token.upper())
        if found:
            number = int(found[3])
            known = number < _PRODUCT_COUNT and _product(number).template.code == found[1]
            return number if known else None
        return _product_from_series(token)

    async def by_image(self, image_url: str) -> list[Candidate]:
        await self._request(1)
        picture = _parse_picture(image_url)
        if picture is None:
            return []
        product = picture.product
        keys = [(product, v) for v in _variants_on_amazon(product)]
        keys += _lookalikes(_product(product).template, product, 3)
        return [_candidate(*key, self.name) for key in keys]

    def usage(self) -> Usage:
        return Usage(self.name, requests=self._requests, tokens=self._tokens)

    def policy(self) -> DataPolicy:
        return DataPolicy()

    async def aclose(self) -> None:
        return None


# ------------------------------------------------------------------------------- pictures


@dataclass(frozen=True, slots=True)
class _Picture:
    product: int
    variant: int
    style: str
    view: int


_PICTURE = re.compile(r"demo://(?:amazon|ebay)/(\d+)/(\d)(?:/([a-z]+))?/(\d)\.jpg")


def _parse_picture(url: str) -> _Picture | None:
    found = _PICTURE.fullmatch(url)
    if not found:
        return None
    picture = _Picture(int(found[1]), int(found[2]), found[3] or "same", int(found[4]))
    return picture if picture.product < _PRODUCT_COUNT else None


class DemoImageFetcher:
    """Draws the picture behind a ``demo://`` URL.

    Variants in size, capacity or pack size share one picture, as they often do in real
    shops. Only colour variants look different.
    """

    async def fetch(self, url: str) -> bytes | None:
        picture = _parse_picture(url)
        if picture is None:
            return None
        color = _color_index(_product(picture.product), picture.variant)
        return _render(picture.product, color, picture.style, picture.view)

    async def aclose(self) -> None:
        return None


@lru_cache(maxsize=512)
def _render(product: int, color: int, style: str, view: int) -> bytes:
    from PIL import Image, ImageDraw

    size = 384
    backdrop = (255, 255, 255)
    if style == "background":
        backdrop = Random(product + 5).choice([(226, 214, 196), (205, 216, 224), (214, 224, 206)])
    image = Image.new("RGB", (size, size), backdrop)
    draw = ImageDraw.Draw(image)
    rng = Random(product * 31 + 7)
    main = _COLORS[color][2]
    dark = tuple(int(c * 0.6) for c in main)
    light = tuple(int(c + (255 - c) * 0.55) for c in main)
    half_w, half_h = rng.randint(70, 150), rng.randint(70, 150)
    turn = rng.uniform(-0.35, 0.35) + (0.45 if view else 0.0) + (0.12 if style == "tilted" else 0)

    def place(x: float, y: float) -> tuple[float, float]:
        """Product coordinates (-1..1) to pixels."""
        px, py = x * half_w, y * half_h
        cos, sin = math.cos(turn), math.sin(turn)
        return size / 2 + px * cos - py * sin, size / 2 + px * sin + py * cos

    def polygon(cx: float, cy: float, rx: float, ry: float, corners: int, fill: object) -> None:
        angles = [math.tau * (i + 0.5) / corners for i in range(corners)]
        draw.polygon(
            [place(cx + rx * math.cos(a), cy + ry * math.sin(a)) for a in angles],
            fill=fill,  # type: ignore[arg-type]
            outline=dark,
        )

    # Outline typical for the kind of product, then details that only this product has.
    silhouette = _product(product).template.silhouette
    polygon(0, 0, 1.25, 1.25, (4, 4, 6, 24, 12, 8)[silhouette], main)
    for _ in range(rng.randint(5, 8)):
        polygon(
            rng.uniform(-0.6, 0.6),
            rng.uniform(-0.6, 0.6),
            rng.uniform(0.12, 0.45),
            rng.uniform(0.12, 0.45),
            rng.choice((3, 4, 5, 24)),
            rng.choice((dark, light, _NEUTRAL_COLOR, (240, 240, 240))),
        )

    quality = 88
    if style == "resized":
        image = image.resize((220, 220), Image.Resampling.BILINEAR)
        quality = 60
    elif style == "cropped":
        image = image.crop((26, 20, size - 18, size - 24))
        ImageDraw.Draw(image).text((20, image.height - 30), "demo-shop", fill=(150, 150, 150))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return out.getvalue()
