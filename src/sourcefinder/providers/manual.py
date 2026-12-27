"""For the review of single results: search links to open, and links that the user pastes.

Nothing here uses the network.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, quote, quote_plus, urlsplit

from ..identifiers import asin_from_url, normalize_asin, normalize_gtin
from ..models import Listing

_NOISE = re.compile(
    r"\b(?:neu(?:ware)?|ovp|top|wow|blitzversand|händler|haendler|original(?:verpackt)?"
    r"|versandkostenfrei|kostenloser versand|gratis versand|sofort lieferbar|angebot|sale"
    r"|vom fachhändler|rechnung|mwst|new|free shipping)\b",
    re.IGNORECASE,
)


def search_title(title: str) -> str:
    """The title without sales talk."""
    text = _NOISE.sub(" ", title)
    text = re.sub(r"[^\w\s.,/&+\-\"'°%()]", " ", text)
    return " ".join(text.split()).strip(" -,/&+") or title.strip()


def manual_search_links(listing: Listing) -> list[tuple[str, str]]:
    """(label, address) of the free searches for this listing, most useful first."""
    links = []
    picture = next((u for u in listing.image_urls if u.startswith("https://")), None)
    if picture:
        address = f"https://lens.google.com/uploadbyurl?url={quote(picture, safe='')}&hl=de"
        links.append(("Google Lens", address))
    code = next((g for g in map(normalize_gtin, listing.gtins) if g), None)
    if code:
        links.append(("Amazon.de (EAN)", f"https://www.amazon.de/s?k={code.lstrip('0')}"))
    title = quote_plus(search_title(listing.title))
    links.append(("Amazon.de", f"https://www.amazon.de/s?k={title}"))
    return links


def asin_from_clipboard(text: str) -> str | None:
    """The product in a copied Amazon.de link, or None.

    Unwraps Google's redirect links. Text that names several products gives None, because
    choosing one would be a guess. Short links (amzn.eu, amzn.to) do not contain the product.
    """
    text = text.strip()
    if len(text) > 20_000:
        return None
    if re.fullmatch(r"B0[0-9A-Za-z]{8}", text):
        return normalize_asin(text)
    found = {asin for word in text.split() if (asin := asin_from_link(word.strip("<>\"'(),")))}
    return found.pop() if len(found) == 1 else None


def asin_from_link(link: str) -> str | None:
    """The product in one link, directly or behind Google's redirect."""
    direct = asin_from_url(link)
    if direct:
        return direct
    try:
        parts = urlsplit(link)
        host = parts.hostname or ""
    except ValueError:
        return None
    if re.fullmatch(r"(?:www\.|lens\.|images\.)?google\.(?:de|com|at|ch)", host):
        query = parse_qs(parts.query)
        targets = [v for key in ("url", "q", "imgrefurl") for v in query.get(key, [])]
        return next((asin for t in targets if (asin := asin_from_url(t))), None)
    return None
