"""Data sources: where listings come from and where Amazon products are looked up.

Everything here is free and needs no account. ``docs/providers.md`` describes the sources,
their rules and their limits.
"""

from __future__ import annotations

from ..config import AppConfig
from ..interfaces import CandidateProvider, ListingProvider
from ..models import ProviderStatus, Source
from .manual import asin_from_clipboard, manual_search_links

__all__ = [
    "asin_from_clipboard",
    "create_candidate_providers",
    "create_listing_provider",
    "manual_search_links",
    "provider_status",
]


def create_listing_provider(source: Source, config: AppConfig) -> ListingProvider:
    if source is Source.DEMO:
        from .demo import DemoListingProvider

        return DemoListingProvider()
    if source is Source.CSV:
        from .csv_import import CsvListingProvider

        return CsvListingProvider()
    from .ebay import EbayShopProvider

    return EbayShopProvider(config)


def create_candidate_providers(source: Source, config: AppConfig) -> list[CandidateProvider]:
    """Text and code search first, picture search second. The engine picks by search mode."""
    if source is Source.DEMO:
        from .demo import DemoCandidateProvider

        return [DemoCandidateProvider()]
    from .amazon import AmazonSearchProvider
    from .lens import GoogleLensProvider

    return [AmazonSearchProvider(config), GoogleLensProvider(config)]


def provider_status(config: AppConfig) -> list[ProviderStatus]:
    """The sites a scan uses. Sends nothing."""

    def pace(seconds: float) -> str:
        return f"At most one page every {seconds:g} s"

    delays, lens = config.browser, config.search.use_lens
    return [
        ProviderStatus("ebay", "ebay", True, pace(delays.ebay_pause)),
        ProviderStatus("amazon_search", "amazon", True, pace(delays.amazon_pause)),
        ProviderStatus("google_lens", "visual", lens, pace(delays.google_pause) if lens else "Off"),
    ]
