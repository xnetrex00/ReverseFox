# ruff: noqa: E501
"""Turning product titles into comparable facts: tokens, sizes, pack counts, model numbers, variants."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import pairwise

from . import vocab
from .brands import find_brands
from .codes import compact

_UMLAUTS = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
        "æ": "ae",
        "ø": "oe",
        "×": "x",
        "✕": "x",
        "✖": "x",
        "″": '"',
        "”": '"',
        "“": '"',
        "„": '"',
        "’": "'",
        "‘": "'",
        "´": "'",
        "`": "'",
        "–": "-",
        "—": "-",
        "‐": "-",
        "‑": "-",
        "−": "-",
        "⌀": " ",
    }
)


def fold(text: object) -> str:
    """Lower case, transliterated umlauts, plain quotes and dashes, single spaces."""
    value = str(text or "").lower().replace("ß", "ss").translate(_UMLAUTS)
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))
    return " ".join(value.replace("''", '"').replace("⁄", "/").split())


# --- measurements ----------------------------------------------------------------------------------
_UNITS: dict[str, tuple[str, float]] = {}
_UNIT_TABLES: dict[str, dict[str, float]] = {
    "length": {
        "mm": 1,
        "millimeter": 1,
        "cm": 10,
        "zentimeter": 10,
        "centimeter": 10,
        "dm": 100,
        "m": 1000,
        "mtr": 1000,
        "meter": 1000,
        "metre": 1000,
        "meters": 1000,
        "km": 1e6,
        "ft": 304.8,
        "feet": 304.8,
    },
    "inch": {"zoll": 1, "inch": 1, "inches": 1, '"': 1},
    "mass": {
        "mg": 0.001,
        "g": 1,
        "gr": 1,
        "gramm": 1,
        "gram": 1,
        "kg": 1000,
        "kilo": 1000,
        "kilogramm": 1000,
        "lb": 453.6,
        "pound": 453.6,
        "pounds": 453.6,
        "lbs": 453.6,
        "oz": 28.35,
    },
    "volume": {
        "ml": 1,
        "milliliter": 1,
        "cl": 10,
        "dl": 100,
        "l": 1000,
        "ltr": 1000,
        "liter": 1000,
        "litre": 1000,
        "liters": 1000,
    },
    "storage": {"mb": 0.001, "gb": 1, "tb": 1000},
    "power": {"mw": 0.001, "w": 1, "watt": 1, "watts": 1, "kw": 1000},
    "energy": {"wh": 1, "kwh": 1000},
    "voltage": {"v": 1, "volt": 1, "volts": 1},
    "current": {"ma": 0.001, "a": 1, "amp": 1, "ampere": 1},
    "charge": {"mah": 1, "ah": 1000},
    "light": {"lm": 1, "lumen": 1, "lumens": 1},
    "kelvin": {"k": 1, "kelvin": 1},
    "frequency": {"hz": 1, "khz": 1e3, "mhz": 1e6, "ghz": 1e9},
    "pressure": {"bar": 1, "psi": 0.0689},
    "pixels": {"mp": 1, "megapixel": 1},
    "dpi": {"dpi": 1},
    "percent": {"%": 1, "prozent": 1},
    "area": {"m2": 1, "qm": 1, "cm2": 0.0001},
    "grammage": {"g/m2": 1, "gsm": 1},
    "denier": {"den": 1},
    "duration": {"h": 1, "std": 1, "stunden": 1, "hours": 1, "min": 1 / 60, "minuten": 1 / 60},
    "ignored": {
        "jahre": 1,
        "jahren": 1,
        "years": 1,
        "year": 1,
        "grad": 1,
        "°": 1,
        "°c": 1,
        "c": 1,
        "monate": 1,
    },
}
for _kind, _table in _UNIT_TABLES.items():
    for _name, _factor in _table.items():
        _UNITS[_name] = (_kind, float(_factor))

UNIT_WORDS = frozenset(_UNITS)
_NUM = r"\d+(?:[.,]\d+)*"
_UNIT_ALT = "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True))
_MEASURE = re.compile(
    rf"(?<!\w)(?<!\d[.,])({_NUM})\s?-?({_UNIT_ALT})(?![a-z0-9²³])(?![-/]\d)(?!/[a-z])"
)
_LENGTH_UNIT = r"(mm|cm|dm|m|zoll|inch|\")"
_DIMS = re.compile(
    rf"(?<![\w/-])(?<!\d[.,])({_NUM})\s?{_LENGTH_UNIT}?\s?x\s?({_NUM})\s?{_LENGTH_UNIT}?"
    rf"(?:\s?x\s?({_NUM})\s?{_LENGTH_UNIT}?)?(?![a-z0-9]|[.,]\d)"
)

# --- pack counts -----------------------------------------------------------------------------------
_PIECES = (
    "stueck|stuecke|stk|pcs|pc|pieces|piece|einheiten|units|count|ct|kapseln|capsules|tabletten|tablets|tabs|pads|"
    "blatt|boegen|sheets|rollen|rolls|beutel|dosen|flaschen|bottles|patronen|karten|cards|riegel|teebeutel|"
    "batterien|windeln|tuecher|wipes|klingen|blades|kissen|glaeser|tassen|teller|stifte|aufkleber|sticker|"
    "schrauben|duebel|haken|filter|masken|kerzen|birnen|gluehbirnen|lampen|st|"
    "waschgaenge|waschladungen|wl|spuelgaenge"
)
_PACKS = "pack|packs|packung|packungen|pk|set|sets|sparpack|vorteilspack|vorratspack|multipack|box|karton|pack\\."
_NOT_UNIT = rf"(?!\s?(?:{_UNIT_ALT})(?![a-z]))(?!\s?x\s?\d)(?![\d.,]*\d)"
_Q_PACK_ER = re.compile(
    rf"(?<!\w)(?<!\d[.,])(\d{{1,4}})\s?-?er(?:[\s-]*({_PACKS}))?(?![a-z0-9])(?!\s?jahre)"
)
_Q_PACK_N = re.compile(rf"(?<!\w)(?<!\d[.,])(\d{{1,4}})\s?-?(?:{_PACKS})(?![a-z0-9])")
_Q_PACK_OF = re.compile(
    rf"(?<![a-z0-9])(?:{_PACKS})\s?(?:of|mit|von|a|zu|=|:)\s?(\d{{1,5}}){_NOT_UNIT}(?![a-z])"
)
_Q_PIECES = re.compile(
    rf"(?<!\w)(?<!\d[.,])(\d{{1,3}}(?:[.,]\d{{3}})|\d{{1,5}})\s?-?(?:{_PIECES})(?![a-z0-9])"
)
_Q_PARTS = re.compile(
    r"(?<!\w)(?<!\d[.,])(\d{1,4})\s?-?(?:teilig(?:e[srnm]?)?|tlg|tlg\.|teilen?|parts)(?![a-z0-9])"
)
#: "2x 2,0 Ah": how many batteries come with a tool. Says nothing about the number of tools.
_Q_BATTERIES = re.compile(rf"(?<!\w)(?<!\d[.,])(\d{{1,2}})\s?x\s?(?={_NUM}\s?-?m?ah(?![a-z]))")
#: "5 Modi", "8-Port", "1200-fach": a property of the product, neither a pack nor a version.
_FEATURE = re.compile(
    rf"(?<!\w)(?<!\d[.,])(\d{{1,5}})\s?-?(?!(?:ein|mehr|viel)fach|(?:trans|sup|ex|im)port|(?:wasch|spuel)gaeng)(?:[a-z]{{2,}}-?)??({'|'.join(sorted(vocab.FEATURES, key=len, reverse=True))})(?![a-z0-9])"
)
_Q_PAIRS = re.compile(
    r"(?<!\w)(?<!\d[.,])(?<!fuer )(?<!bis zu )(?<!for )(\d{1,3})\s?-?(?:paar|pairs|pair)(?![a-z0-9])"
)
_Q_LABEL = re.compile(
    rf"(?<![a-z0-9])(?:ve|vpe|anzahl|stueckzahl|inhalt|menge)\s?[:=]?\s?(\d{{1,5}}){_NOT_UNIT}(?![a-z])"
)
_NOT_COUNTED = (
    r"(?![sl](?![a-z])|usb|hdmi|lan|sata|ddr|typ|type|displayport|dp\b|vga|dvi|aux|pcie|m\.2|zoom|optisch|optical|digital|"
    r"vergroesserung|magnification|speed|geschwindigkeit|port|ports|anschluss|anschluesse)"
)
_Q_TIMES = re.compile(rf"(?<!\w)(?<!\d[.,])(\d{{1,3}})(?:x\s?|\sx\s){_NOT_COUNTED}(?=[a-z(])")
_Q_TIMES_MEASURE = re.compile(
    rf"(?<![\w.,x])(?:(\d{{1,3}})x\s(?=\d)|(\d{{1,3}})\s?x\s?(?={_NUM}\s?(?:ml|cl|l|liter|g|gr|gramm|kg|mg|mah|gb|tb|"
    rf"{_PIECES})(?![a-z0-9])))"
)
_Q_TRAILING = re.compile(r"(?:[(\[]\s?x\s?(\d{1,3})\s?[)\]]|\sx\s?(\d{1,3})$)")
_Q_WORDS = re.compile(
    r"(?<![a-z])(doppel|zweier|duo|twin|dreier|triple|trio|vierer|fuenfer|sechser|achter|zehner)[\s-]?(?:pack|packung|set)(?![a-z])"
)
_WORD_COUNT = {
    "doppel": 2,
    "zweier": 2,
    "duo": 2,
    "twin": 2,
    "dreier": 3,
    "triple": 3,
    "trio": 3,
    "vierer": 4,
    "fuenfer": 5,
    "sechser": 6,
    "achter": 8,
    "zehner": 10,
}

# --- sizes -----------------------------------------------------------------------------------------
_LETTER_SIZE = r"(?:[2-6]\s?xl|x{0,4}s|x{1,4}l|m|l)"
_SIZE_LABEL = re.compile(
    rf"(?<![a-z0-9])(?:gr|groesse|size|konfektionsgroesse|schuhgroesse)[\s.:]+(?:eu\s?)?"
    rf"({_LETTER_SIZE}(?:\s?[/-]\s?{_LETTER_SIZE})?|\d{{2,3}}(?:[.,]5)?(?:\s?[/-]\s?\d{{2,3}})?"
    rf"|\d(?:[.,]5)?(?!\s?(?:[x/-]|{_UNIT_ALT}|jahre?|years?|monate?|months?|teil|personen|stueck)(?![a-z])))"
    rf"(?![a-z0-9]|[.,]\d)"
)
_SIZE_BARE = re.compile(r"(?<![a-z0-9-])([2-6]xl|x{1,4}s|x{1,4}l)(?![a-z0-9-])")
_SIZE_ENCLOSED = re.compile(rf"[(\[,|/]\s?({_LETTER_SIZE})\s?(?=[)\],|/]|$)")
_SIZE_EU = re.compile(r"(?<![a-z0-9])(?:eu\s?(\d{2}(?:[.,]5)?)|(\d{2}(?:[.,]5)?)\s?eu)(?![a-z0-9])")
#: "8.5 B(M) US", "10 M US", "6 WW Wide US", "9 UK": not metres.
_SIZE_US = re.compile(
    r"(?<!\w)(?<!\d[.,])(\d{1,2}(?:[.,]5)?)\s(?:(?:[a-e](?:\([mw]\))?|[mnw]|w{2,4}|xw|wide|calf|narrow|medium|weit|regular)\)?\s)*"
    r"(us|uk)(?![a-z])"
)
#: "Für 20 Paar Schuhe", "für 4 Personen": not a model that it is made for.
_FOR_HOW_MANY = re.compile(
    r"(?<![\w.,])\d{1,3}(?: ?- ?\d{1,3})? (?:paar|pairs?|personen?|people|persons|jahren?|years|monate"
    r"|kinder|hunde|katzen|schuhe|flaschen|bottles|fahrraeder|bikes|tassen|teller|karten|cards|buecher"
    r"|cds|dvds|bilder|fotos|kleider|jacken|zimmer|raeume|tage|stunden|spieler|players)(?![a-z])"
)
#: "M4x20" and "M4 x 20 mm"
_SCREW = re.compile(r"(?<![a-z0-9])m(\d{1,2}) ?x ?(\d{1,3})(?![\d.,]*\d)")
#: "3-6 Monate" is a size of clothes and dummies. "3-6 Jahre" only says who a toy is for.
_MONTHS = re.compile(
    r"(?<![\w.,])(\d{1,2}) ?(?:-|bis) ?(\d{1,2}) ?(?:monaten?|months?|mon\.?)(?![a-z])"
)
_BRA = re.compile(r"(?<![a-z])(?:[a-z]*bhs?|bras?|bustier|buestenhalter|bikini|bikinis)(?![a-z])")
_CUP = re.compile(r"(?<![\w.,])([6-9][05]|1[0-2][05]) ?([a-hj]{1,2})(?!\w)")
_RESOLUTION = re.compile(r"(?<![\w.,/-])([24568]k)(?![\w-])")
#: "80x80 Kissen", "10x15 Karten": how large they are, not how many.
_SIZE_OF_GOODS = re.compile(
    r"(?<![\w.,x])(?<!x )(\d{2,3} ?x ?\d{2,3}) (?=(?:kissen|tuecher|karten|aufkleber|sticker)(?![a-z]))"
)
#: Sheets that fit two mattresses: "140-160 x 200" is "140x200 - 160x200".
_TWO_WIDTHS = re.compile(r"(?<![\w.,x/-])(\d{2,3}) ?[-/] ?(\d{2,3}) ?x ?(\d{3})(?![\w.,]*\d| ?x)")
_NEGATED = re.compile(r"(?<![a-z])(?:nicht|ohne|without|not|non|kein|keine|keinen)[ -]([a-z]{4,})")
_FROM_TO = re.compile(r"(?<![\w-])([a-z][\w.-]+) (?:auf|to) ([a-z][\w.-]+)")
_TYPE = re.compile(r"(?<![a-z])typ(?:e|en)?[ -]([a-z]\d?|\d{1,2}[a-z]?)(?![a-z0-9])")
#: "Ring, 8, weiß": a number by itself between two commas.
_SIZE_ALONE = re.compile(
    r"(?<=[,;|])(?<!\d,)\s*((?![123]\b)\d{1,2}(?:[.,]5)?)\s*(?=[;|]|$|,(?!\d))"
)
_SIZE_JEANS = re.compile(r"(?<![a-z0-9])w\s?(\d{2})\s?/?\s?l\s?(\d{2})(?![a-z0-9])")
_SIZE_CAPITAL = re.compile(
    r"(?:(?<=\s)|(?<=[(\[,|]))(?<!Typ )(?<!Model )[SML](?![\w&+'-]|\.\w)"
)  # needs the original spelling
_AMOUNT_BEFORE = re.compile(r"(?:^|[\s(x])[\d.,]+\s$")
_ONE_SIZE = re.compile(r"^(einheitsgroesse|one ?size|onesize|universal|standard|os)$")

# --- technical codes that look like model numbers but name a standard ------------------------------
_CODE_CLASSES: list[tuple[str, re.Pattern[str]]] = [
    (name, re.compile(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])"))
    for name, pattern in {
        "protection": r"ip\s?([x\d]\d[k]?)",
        "lamp base": r"(e14|e27|e40|gu\s?10|gu\s?5[.,]3|gx53|g9|g4|g13|g23|g24|b22|b15|r7s|mr16|mr11)",
        "memory type": r"(ddr\s?\dl?x?)",
        "network category": r"cat[\s.-]?(\d[a-z]?)",
        "thread": r"(m(?:[3-9]|[1-3]\d))(?:\s?x\s?\d+)?",
        "paper format": r"(?:din[\s-]?)?(a\d)",
        "battery type": r"(aaa|aa|mignon|micro aaa|cr\d{4}|lr\d{1,4}|18650|21700|9v block)",
        "bluetooth": r"(?:bluetooth|bt)\s?(?:v|version)?\s?(\d(?:[.,]\d)?)",
        "hdmi": r"hdmi\s?(\d[.,]\d)",
        "wifi": r"(?:wifi|wi-fi|wlan)\s?(\d[e]?)",
        "resolution": r"(720p|1080p|1440p|2160p|4k|8k|uhd|full ?hd|fhd|qhd|wqhd)",
        "connector": r"(usb[\s-]?c|typ[\s-]?c|type[\s-]?c|usb[\s-]?a|micro[\s-]?usb|mini[\s-]?usb|lightning)",
        "mobile network": r"([345]g)",
    }.items()
]
_CODE_ALIASES = {
    "typc": "usbc",
    "typec": "usbc",
    "fullhd": "1080p",
    "fhd": "1080p",
    "uhd": "4k",
    "2160p": "4k",
    "qhd": "1440p",
    "wqhd": "1440p",
    "mignon": "aa",
    "microaaa": "aaa",
}
_IGNORED_CODES = re.compile(
    r"^(?:\d{1,2}in\d|3d|2d|mp3|mp4|h26[45]|24h|24/7|360|\d+(?:er|fach|stufig|x|te|ter|st|nd|rd|th))$"
)
_YEAR = re.compile(r"^(?:19[5-9]\d|20[0-4]\d)$")
_CODE_TOKEN = re.compile(r"[a-z0-9]+(?:[-/.+][a-z0-9]+)*\+?")
_TOKEN = re.compile(r"[a-z]+(?:'[a-z]+)?|\d+(?:[.,]\d+)?[a-z]*|[a-z]+\d+")
_WORD = re.compile(r"[a-z0-9]+(?:[.,]\d+)?")
_COMPAT = re.compile(
    r"(?<![a-z])(?:fuer|for|passend|kompatibel mit|compatible with|kompatibel|compatible|geeignet fuer)(?![a-z])"
)

#: "für Kinder ab 9", "für Zuhause": the words after "für" name no device.
_FOR_PEOPLE = re.compile(
    r"\s*(?:(?:den|die|das|alle|jeden|unsere|ihre?n?|kleine|grosse)\s)*"
    rf"(?:{'|'.join(sorted(vocab.PEOPLE_AND_PLACES, key=len, reverse=True))})(?![a-z])"
)


def parse_number(text: str) -> float:
    """Numbers in German or English notation: "1,5", "1.5", "10.000", "1.234,5"."""
    if re.fullmatch(r"[1-9]\d{0,2}(?:[.,]\d{3})+", text):
        return float(re.sub(r"[.,]", "", text))
    if "," in text and "." in text:
        text = text.replace("," if text.rfind(".") > text.rfind(",") else ".", "")
    text = text.replace(",", ".")
    head, _, tail = text.rpartition(".")
    return float(head.replace(".", "") + "." + tail) if head else float(tail)


@dataclass(frozen=True)
class Dims:
    values: tuple[float, ...]
    unit: str | None  # None when the title gives bare numbers

    def variants(self) -> list[tuple[float, ...]]:
        factors = [_dim_factor(self.unit)] if self.unit else [1.0, 10.0, 1000.0, 25.4]
        return [tuple(sorted(v * f for v in self.values)) for f in factors]


def _dim_factor(unit: str) -> float:
    kind, factor = _UNITS[unit]
    return factor * 25.4 if kind == "inch" else factor


@dataclass(frozen=True)
class Facts:
    """Everything that can be read from one title or attribute text."""

    folded: str = ""
    tokens: tuple[str, ...] = ()
    measures: dict[str, frozenset[float]] = field(default_factory=dict)
    dims: tuple[Dims, ...] = ()
    counts: frozenset[int] = (
        frozenset()
    )  # plausible totals of units per sale; empty when not stated
    pairs: int | None = None
    sizes: frozenset[str] = frozenset()
    codes: dict[str, frozenset[str]] = field(default_factory=dict)
    models: frozenset[str] = frozenset()
    joined: frozenset[str] = (
        frozenset()
    )  # adjacent tokens glued together, to find split model numbers
    numbers: dict[str, frozenset[str]] = field(
        default_factory=dict
    )  # number -> words in front of it
    target_models: frozenset[str] = frozenset()  # after "für" / "kompatibel mit"
    target_numbers: dict[str, frozenset[str]] = field(default_factory=dict)
    target_tokens: frozenset[str] = frozenset()
    colors: frozenset[str] = frozenset()
    materials: frozenset[str] = frozenset()
    flavors: frozenset[str] = frozenset()
    axes: dict[str, frozenset[str]] = field(default_factory=dict)
    #: "Nicht dimmbar", "ohne Deckel": what the product is said not to be or have.
    negated: frozenset[str] = frozenset()
    #: "HDMI auf DisplayPort": an adapter works in one direction.
    ways: frozenset[tuple[str, str]] = frozenset()
    #: "Typ C", "Type 2"
    types: frozenset[str] = frozenset()
    editions: frozenset[str] = frozenset()
    goods: tuple[str, ...] = ()  # words up to "mit" or a comma: what is sold, without its scope
    wording: tuple[str, ...] = ()  # what the title says, in its order, without counts and measures
    describing: frozenset[str] = frozenset()  # editions that may be plain words, as in "Mini Mixer"
    only_parts: bool = False  # ``counts`` tells how many parts a set has, not how many are sold
    batteries: frozenset[int] = frozenset()
    features: dict[str, frozenset[int]] = field(default_factory=dict)  # "modes" -> {5}
    brands: frozenset[str] = (
        frozenset()
    )  # known brands of the product itself, not of its target device
    opening: str = (
        ""  # first word that is no everyday word: Amazon titles usually start with the brand
    )
    is_part: bool = False
    is_empty_box: bool = False
    is_bundle: bool = False


def canonical_token(word: str) -> str:
    return vocab.SYNONYMS.get(word, word)


def tokenize(folded: str) -> tuple[str, ...]:
    return tuple(canonical_token(t) for t in _WORD.findall(folded))


def content_tokens(folded: str) -> list[str]:
    """Tokens that describe the product, without stop words and sales phrases."""
    return [
        t for t in _WORD.findall(folded) if t not in vocab.STOPWORDS and t not in vocab.MARKETING
    ]


class _Masker:
    """Collects matches and blanks them out, so that no number is read twice."""

    def __init__(self, text: str) -> None:
        self.text = text

    def take(self, pattern: re.Pattern[str], keep_words: bool = False) -> list[re.Match[str]]:
        found = list(pattern.finditer(self.text))
        for match in reversed(found):
            start, end = match.span()
            filler = re.sub(r"\d", " ", match.group()) if keep_words else " " * (end - start)
            self.text = self.text[:start] + filler + self.text[end:]
        return found


def _count_totals(multiplier: int, packs: set[int], pieces: set[int]) -> frozenset[int]:
    if not packs and not pieces:
        return frozenset({multiplier}) if multiplier > 1 else frozenset()
    if packs and pieces:
        base = {p if p == q else p * q for p in packs for q in pieces} | {
            max(max(packs), max(pieces))
        }
    else:
        base = packs or pieces
    if multiplier <= 1:
        return frozenset(base)
    return frozenset(
        {b * multiplier for b in base} | ({multiplier} if multiplier in base else set())
    )


def _numbers_and_models(segment: str) -> tuple[frozenset[str], dict[str, frozenset[str]]]:
    models: set[str] = set()
    numbers: dict[str, set[str]] = {}
    previous = ""
    for match in _CODE_TOKEN.finditer(segment):
        raw = match.group()
        if not any(c.isdigit() for c in raw):
            previous = canonical_token(raw)
            continue
        code = compact(raw)
        if _IGNORED_CODES.match(raw):
            continue
        has_letter = any(c.isalpha() for c in code)
        if (has_letter and len(code) >= 4) or (
            code.isdigit() and len(code) >= 5 and "/" not in raw
        ):
            models.add(code)
        elif has_letter:
            numbers.setdefault(code.lower(), set()).add(previous)  # "s21", "x5", "g7"
        else:
            for part in re.split(r"[-/+]", raw):
                if part.isdigit() or re.fullmatch(r"\d+[.,]\d+", part):
                    key = part.replace(",", ".").lstrip("0") or "0"
                    numbers.setdefault(key, set()).add(previous)
    return frozenset(models), {k: frozenset(v) for k, v in numbers.items()}


def _joined(tokens: list[str]) -> frozenset[str]:
    glued: set[str] = set()
    for i in range(len(tokens)):
        text = ""
        for token in tokens[i : i + 4]:
            text += token
            if len(text) >= 4 and any(c.isdigit() for c in text):
                glued.add(text.upper())
    return frozenset(glued)


def _split_target(text: str) -> tuple[str, str]:
    """Separate "Hülle" from "iPhone 15" in "Hülle für iPhone 15, schwarz"."""
    match = next((m for m in _COMPAT.finditer(text) if not _FOR_PEOPLE.match(text, m.end())), None)
    if not match:
        return text, ""
    head, tail = text[: match.start()], text[match.end() :]
    end = len(tail)
    for delimiter in re.finditer(r"[,;|(\[]|\s-\s", tail):
        following = tail[delimiter.end() :].split()
        if not following or not any(c.isdigit() for c in following[0]):
            end = delimiter.start()
            break
    return head + " | " + tail[end:], tail[:end]


@lru_cache(maxsize=50_000)
def parse(text: str) -> Facts:
    folded = fold(text)
    both = _TWO_WIDTHS.sub(r"\1x\3, \2x\3", folded)
    mask = _Masker(_SIZE_OF_GOODS.sub(r"\1, ", both))

    codes: dict[str, set[str]] = {}
    for name, pattern in _CODE_CLASSES:
        for match in mask.take(pattern):
            value = re.sub(r"[\s-]", "", match.group(1)).replace(",", ".")
            codes.setdefault(name, set()).add(_CODE_ALIASES.get(value, value))

    sizes = {f"w{m.group(1)}l{m.group(2)}" for m in mask.take(_SIZE_JEANS)}
    sizes |= {f"{m.group(2)} {parse_number(m.group(1)):g}" for m in mask.take(_SIZE_US)}
    for pattern in (_SIZE_LABEL, _SIZE_EU, _SIZE_ALONE):
        for match in mask.take(pattern):
            sizes.update(normalize_size(next(g for g in match.groups() if g)))

    features: dict[str, set[int]] = {}
    for match in mask.take(_FEATURE):
        features.setdefault(vocab.FEATURES[match.group(2)], set()).add(int(match.group(1)))
    batteries = {int(m.group(1)) for m in mask.take(_Q_BATTERIES)}

    multiplier = 1
    packs: set[int] = set()
    pieces: set[int] = set()
    for match in mask.take(_Q_WORDS):
        packs.add(_WORD_COUNT[match.group(1)])
    for match in mask.take(_Q_PARTS, keep_words=True):
        pieces.add(int(match.group(1)))
    parts = set(pieces)
    for match in mask.take(_Q_TIMES_MEASURE):
        multiplier *= int(match.group(1) or match.group(2))
    dims = []
    for match in mask.take(_DIMS):
        a, ua, b, ub, c, uc = match.groups()
        unit = uc or ub or ua
        dims.append(Dims(tuple(parse_number(v) for v in (a, b, c) if v), unit))
    for match in mask.take(_Q_PACK_ER, keep_words=True):
        if match.group(2) or match.group(1) not in {"50", "60", "70", "80", "90"}:
            packs.add(int(match.group(1)))
    for pattern in (_Q_PACK_OF, _Q_PACK_N):
        packs.update(int(m.group(1)) for m in mask.take(pattern))
    pair_counts = [int(m.group(1)) for m in mask.take(_Q_PAIRS)]
    for match in mask.take(_Q_PIECES, keep_words=True):
        pieces.add(int(parse_number(match.group(1))))
    pieces.update(int(m.group(1)) for m in mask.take(_Q_LABEL))
    for pattern in (_Q_TIMES, _Q_TRAILING):
        for match in mask.take(pattern):
            multiplier *= int(next(g for g in match.groups() if g))
    counts = _count_totals(max(1, multiplier), packs - {0}, pieces - {0})

    measures: dict[str, set[float]] = {}
    for match in mask.take(_MEASURE):
        kind, factor = _UNITS[match.group(2)]
        amount = parse_number(match.group(1)) * factor
        if kind != "ignored" and not (kind == "kelvin" and amount < 1000):
            measures.setdefault(kind, set()).add(round(amount, 4))

    for pattern in (_SIZE_BARE, _SIZE_ENCLOSED):
        for match in mask.take(pattern):
            sizes.update(normalize_size(match.group(1)))
    for match in _SIZE_CAPITAL.finditer(text):
        if not _AMOUNT_BEFORE.search(text[: match.start()]):  # "5 L" is a volume
            sizes.add(match.group().lower())

    sizes.update(f"m{m[1]}x{m[2]}" for m in _SCREW.finditer(folded))
    sizes.update(f"{m[1]}-{m[2]} months" for m in _MONTHS.finditer(folded))
    if _BRA.search(folded):
        sizes.update(f"{m[1]}{m[2]}" for m in _CUP.finditer(folded))

    main, target = _split_target(mask.text)
    models, numbers = _numbers_and_models(main)
    target_models, target_numbers = _numbers_and_models(_FOR_HOW_MANY.sub(" ", target))

    plain = _WORD.findall(folded)
    words = set(plain)
    pairs_of_words = {a + b for a, b in pairwise(plain)}
    main_words = _WORD.findall(main)
    target_words = [t for t in _WORD.findall(target) if t not in vocab.STOPWORDS]
    editions = {
        w
        for i, w in enumerate(main_words)
        if (
            w in vocab.EDITIONS or (w in vocab.EDITIONS_OF_A_MODEL and _ends_a_model(main_words, i))
        )
        and not (
            w == "pro"
            and i + 1 < len(main_words)
            and main_words[i + 1] in {"stueck", "person", "tag", "set", "packung"}
        )
    } | (pairs_of_words & {"digitaledition", "discedition"})
    describing = {
        w
        for w in editions & vocab.DESCRIBING_EDITIONS
        if not any(_ends_a_model(main_words, i) for i, x in enumerate(main_words) if x == w)
    }
    if re.search(r"(?<![a-z])(?:offene[rnm]?|open) front(?![a-z])", folded):
        words.discard("front")  # of a cardigan
    axes = {}
    for axis, table in vocab.AXES.items():
        if values := frozenset(table[w] for w in words | pairs_of_words if w in table):
            axes[axis] = values
    if resolutions := frozenset(_RESOLUTION.findall(folded)):
        axes["resolution"] = resolutions
    colors = frozenset(vocab.COLORS[w] for w in words if w in vocab.COLORS)
    if "schwarzweiss" in words or "blackwhite" in words:
        colors |= {"black", "white"}

    negated = frozenset(
        canonical_token(w) for w in _NEGATED.findall(folded) if w not in vocab.STOPWORDS
    )
    ways = frozenset((m[1], m[2]) for m in _FROM_TO.finditer(folded))
    types = frozenset(t.upper() for t in _TYPE.findall(folded))
    head = _WORD.findall(_split_target(folded)[0])
    wording = tuple(
        canonical_token(w)
        for w in content_tokens(mask.text)
        if w not in vocab.GENERIC and (len(w) > 1 or w.isdigit())
    )

    return Facts(
        folded=folded,
        tokens=tokenize(folded),
        wording=wording,
        measures={k: frozenset(v) for k, v in measures.items()},
        dims=tuple(dims),
        counts=counts,
        pairs=pair_counts[0] if len(set(pair_counts)) == 1 else None,
        sizes=frozenset(sizes),
        codes={k: frozenset(v) for k, v in codes.items()},
        models=models,
        joined=_joined(plain),
        numbers=numbers,
        target_models=target_models,
        target_numbers=target_numbers,
        target_tokens=frozenset(canonical_token(t) for t in target_words),
        colors=colors,
        materials=frozenset(vocab.MATERIALS[w] for w in words if w in vocab.MATERIALS),
        flavors=frozenset(vocab.FLAVORS[w] for w in words if w in vocab.FLAVORS),
        axes=axes,
        negated=negated,
        types=types,
        ways=ways,
        editions=frozenset(editions),
        goods=_goods(folded),
        describing=frozenset(describing),
        only_parts=bool(parts) and not packs - {0} and pieces - {0} == parts and multiplier <= 1,
        batteries=frozenset(batteries),
        features={k: frozenset(v) for k, v in features.items()},
        brands=find_brands(head),
        opening=head[0] if head and _could_be_brand(head[0]) else "",
        is_part=bool(main_words)
        and any(w.startswith("ersatz") or w in {"spare", "replacement"} for w in main_words),
        is_empty_box=bool(words & vocab.EMPTY_BOX)
        or bool(re.search(r"\b(nur|leere?) (ovp|karton|verpackung|box)\b", folded)),
        is_bundle=bool(words & vocab.BUNDLE_MARKERS) or " + " in folded,
    )


_AFTER_GOODS = re.compile(r"[,|(\[+:]|\s-\s|\s(?:mit|inkl|incl|inklusive|inclusive|with)(?![a-z])")


def _goods(folded: str) -> tuple[str, ...]:
    ends = (m.start() for m in _AFTER_GOODS.finditer(folded))
    end = next((e for e in ends if len(_WORD.findall(folded[:e])) >= 3), len(folded))
    return tuple(_WORD.findall(folded[:end]))


def _ends_a_model(words: list[str], at: int) -> bool:
    """Whether the word follows a number, as "Mini" does in "iPhone 13 Mini"."""
    return at > 0 and any(c.isdigit() for c in words[at - 1])


def _could_be_brand(word: str) -> bool:
    known = (
        vocab.SYNONYMS,
        vocab.COLORS,
        vocab.MATERIALS,
        vocab.FLAVORS,
        vocab.GENERIC,
        vocab.MARKETING,
        vocab.STOPWORDS,
        vocab.EDITIONS,
        vocab.PART_MARKERS,
    )
    if len(word) < 3 or not word.isalpha() or vocab.names_goods(word):
        return False
    return not any(word in table for table in known)


def normalize_size(value: object) -> set[str]:
    """Clothing and shoe sizes in one notation: "XXL" -> "2xl", "42,5" -> "42.5"."""
    text = fold(value)
    if not text or _ONE_SIZE.match(text):
        return set()
    if jeans := _SIZE_JEANS.search(text):
        return {f"w{jeans.group(1)}l{jeans.group(2)}"}
    text = re.sub(r"^(?:gr|groesse|size|eu|de)[\s.:]*|\s?(?:eu|de)$", "", text).replace(",", ".")
    sizes = set()
    for part in re.split(r"\s?[/|;]\s?", text):
        part = part.strip()
        if re.fullmatch(r"x{2,4}[sl]", part):
            part = f"{len(part) - 1}x{part[-1]}"
        if re.fullmatch(r"[2-6]\s?x[sl]|x?[sl]|m|\d{1,3}(?:\.\d)?(?:-\d{2,3})?", part):
            sizes.add(part.replace(" ", ""))
    return sizes
