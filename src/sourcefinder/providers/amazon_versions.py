"""The other versions of a product, as Amazon's product page names them.

The page's script lists the ASIN of every version with its size, colour and so on. Amazon's search
shows only one of them, often not the one that the listing sells.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from typing import Any

from ..identifiers import normalize_asin
from ..models import ONE_VERSION, VERSIONS, Candidate
from .text import squeeze

log = logging.getLogger(__name__)

#: A few products have thousands. They would cost more time than they are worth.
MAX_VERSIONS = 400

#: Pictures of a product that are worth comparing. The later ones show details and size charts.
MAX_PICTURES = 8

#: The place for the choice of versions is on every page. It is empty if there is nothing to choose.
_NO_CHOICE = re.compile(r"""<div\b[^>]*\bid=["']twister_feature_div["'][^>]*>\s*</div>""")
_CHOICES = re.compile(
    r"""dimensionValuesDisplayData|dimensionToAsinMap|variationDisplayLabels|asinVariationValues"""
    r"""|id=["'](?:variation_|native_dropdown_selected|inline-twister-row|tp-inline-twister)"""
    r"""|data-(?:defaultasin|dp-url)|twister-js-init"""
)
_VIDEO = re.compile(r"play-?(?:icon|button)|PKmb|PKdp", re.IGNORECASE)
_SIZED = re.compile(r"\._[^/]+_(?=\.\w+$)")

_WORD = re.compile(r"\d+(?:[.,]\d+)?|[^\W\d_]+")
_COLOUR = re.compile(r"^(?:farbe|colou?r|farbname)$", re.IGNORECASE)
_SIZE = re.compile(r"^(?:größe|size)$", re.IGNORECASE)
#: Versions that differ only in these share their pictures.
_SAME_LOOK = re.compile(
    r"größe|size|länge|length|breite|width|anzahl|stück|menge|pack|gewicht|weight|volumen|volume"
    r"|kapazität|capacity|speicher|storage",
    re.IGNORECASE,
)


def with_versions(html: str, product: Candidate) -> list[Candidate]:
    """The product with its own size and colour, and then its other versions."""
    product = replace(product, image_urls=_gallery(html, product.image_urls))
    values = _after(html, "dimensionValuesDisplayData")
    labels = _labels(html)
    if not isinstance(values, dict) or not labels:
        if _NO_CHOICE.search(html) and not _CHOICES.search(html):
            single = {**product.attributes, VERSIONS: ONE_VERSION}
            product = replace(product, attributes=single)
        return [product]
    versions = {
        asin: tuple(squeeze(str(v)) for v in stated)
        for key, stated in values.items()
        if (asin := normalize_asin(key)) and isinstance(stated, list) and len(stated) == len(labels)
    }
    own = versions.get(product.asin)
    if own is None or len(versions) > MAX_VERSIONS:
        log.info("Product page: %d versions, not used", len(versions))
        return [product]
    parent = normalize_asin(_after(html, "parentAsin"))
    #: What the buyer can choose. A single colour is no choice.
    options = zip(*versions.values(), strict=True)
    choices = [name for name, stated in zip(labels, options, strict=True) if len(set(stated)) > 1]
    base = _without(product.title, own)
    pictures = _pictures(html)
    found = []
    for asin, stated in versions.items():
        named = dict(zip(labels, stated, strict=True))
        same_look = all(
            mine == theirs or _SAME_LOOK.search(name)
            for name, mine, theirs in zip(labels, own, stated, strict=True)
        )
        picture = next((pictures[v] for v in (" ".join(stated), *stated) if v in pictures), None)
        version = Candidate(
            asin=asin,
            title=_titled(_without_words(base, own, stated), named),
            image_urls=product.image_urls if same_look else (picture,) if picture else (),
            brand=product.brand,
            attributes=named,
            source=product.source,
        )
        if asin == product.asin:
            version = replace(
                product,
                title=_titled(base, named) if product.title else "",
                attributes={**product.attributes, **named},
            )
        choice = ", ".join(choices) or ONE_VERSION
        version = replace(version, attributes={**version.attributes, VERSIONS: choice})
        found.append(
            replace(
                version,
                parent_asin=parent,
                color=next((v for k, v in named.items() if _COLOUR.match(k)), version.color),
                size=next((v for k, v in named.items() if _SIZE.match(k)), version.size),
            )
        )
    found.sort(key=lambda c: c.asin != product.asin)
    return found


def _after(html: str, name: str) -> Any:
    """The JSON value that follows ``"name" :`` in a script of the page. None if there is none."""
    for match in re.finditer(rf'"{name}"\s*:\s*', html):
        try:
            value, _ = json.JSONDecoder().raw_decode(html, match.end())
        except ValueError:
            continue
        if value:
            return value
    return None


def _labels(html: str) -> list[str]:
    shown = _after(html, "dimensionsDisplay")
    if isinstance(shown, list) and shown:
        return [squeeze(str(label)) for label in shown]
    names, labels = _after(html, "dimensions"), _after(html, "variationDisplayLabels")
    if isinstance(names, list) and isinstance(labels, dict) and all(n in labels for n in names):
        return [squeeze(str(labels[n])) for n in names]
    return []


def _gallery(html: str, main: tuple[str, ...]) -> tuple[str, ...]:
    """All pictures of the product, the main one first. The seller may have taken any of them."""
    found = list(main)
    if match := re.search(r"""["']colorImages["']\s*:\s*\{\s*["']initial["']\s*:\s*""", html):
        try:
            pictures, _ = json.JSONDecoder().raw_decode(html, match.end())
        except ValueError:
            pictures = []
        for picture in pictures if isinstance(pictures, list) else ():
            if isinstance(picture, dict):
                found.append(str(picture.get("hiRes") or picture.get("large") or ""))
    addresses = (_SIZED.sub("", url) for url in found if not _VIDEO.search(url))
    return tuple(dict.fromkeys(u for u in addresses if u.startswith("https://")))[:MAX_PICTURES]


def _pictures(html: str) -> dict[str, str]:
    """The main picture of each colour, where the page has them."""
    at = html.find('"colorImages"')
    if at < 0:
        return {}
    # The block stands in a string of the script, which writes ' as \'.
    images = _after(html[at : at + 2_000_000].replace("\\'", "'"), "colorImages")
    found: dict[str, str] = {}
    for colour, pictures in images.items() if isinstance(images, dict) else ():
        first = pictures[0] if isinstance(pictures, list) and pictures else None
        url = (first.get("hiRes") or first.get("large")) if isinstance(first, dict) else None
        if isinstance(url, str) and url.startswith("https://"):
            found[squeeze(colour)] = _SIZED.sub("", url)
    return found


def _without(title: str, values: tuple[str, ...]) -> str:
    """The title without what is only true for this version."""
    for value in sorted(values, key=len, reverse=True):
        before = r"[\s,;|/(\[-]*(?<!\w)"
        if len(value) < 3:  # "M" or "39" could be part of anything, so it has to stand by itself
            before = r"[,;|/(\[-]\s*(?:Gr(?:öße|\.)?\s*)?"
        title = re.sub(rf"{before}{re.escape(value)}(?!\w)\s*[)\]]?", " ", title, flags=re.I)
    return squeeze(re.sub(r"\s+([,;)])", r"\1", title)).strip(" ,;|-")


def _without_words(title: str, own: tuple[str, ...], stated: tuple[str, ...]) -> str:
    """The title for another version: "10er Pack" goes too if the page's own is "10 Stück"."""
    kept = set(_WORD.findall(" ".join(stated).casefold()))
    for word in _WORD.findall(" ".join(own)):
        if word.casefold() in kept:
            continue
        if word[0].isdigit():
            pattern = rf"(?<![\w.,]){re.escape(word)}(?![.,]?\d)[^\W\d_]*"
        elif len(word) < 3:
            pattern = rf"(?<!\w){word}(?!\w)"
        else:
            pattern = rf"(?i:(?<!\w){word}(?:e[nmrs]?)?(?!\w))"
        title = re.sub(pattern, " ", title)
    return squeeze(re.sub(r"\s+([,;)])", r"\1", title)).strip(" ,;|-")


def _titled(base: str, named: dict[str, str]) -> str:
    """As Amazon itself writes it: "Sandalen für Damen, Beige, 39 EU"."""
    parts = [
        f"{name} {value}" if re.fullmatch(r"[\d.,/ -]+|\w", value) else value
        for name, value in named.items()
    ]
    return ", ".join([base, *(p for p in parts if p.casefold() not in base.casefold())])
