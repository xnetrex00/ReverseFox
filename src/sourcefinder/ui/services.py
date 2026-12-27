"""Everything the window needs besides the controller, in one place so that tests can swap it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sourcefinder.interfaces import ImageFetcher
from sourcefinder.models import Listing


@dataclass(frozen=True)
class Services:
    fetcher: ImageFetcher
    #: Label and browser address of every free search for a product, best first.
    search_links: Callable[[Listing], list[tuple[str, str]]]
    #: The ASIN in copied text, if there is one.
    copied_asin: Callable[[str], str | None]
