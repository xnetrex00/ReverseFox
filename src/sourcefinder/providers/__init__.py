"""Data sources: where listings come from and where Amazon products are looked up."""

from __future__ import annotations

from ..config import AppConfig
from ..credentials import CredentialStore
from ..interfaces import CandidateProvider, ListingProvider, NotConfigured
from ..models import ProviderStatus, Source


def create_listing_provider(
    source: Source, config: AppConfig, credentials: CredentialStore
) -> ListingProvider:
    if source is Source.DEMO:
        from .demo import DemoListingProvider

        return DemoListingProvider()
    raise NotConfigured("This data source is not available yet")


def create_candidate_providers(
    source: Source, config: AppConfig, credentials: CredentialStore
) -> list[CandidateProvider]:
    """Providers in the order they should be asked, cheapest first."""
    if source is Source.DEMO:
        from .demo import DemoCandidateProvider

        return [DemoCandidateProvider()]
    raise NotConfigured("No Amazon data source is set up")


def provider_status(config: AppConfig, credentials: CredentialStore) -> list[ProviderStatus]:
    """What is set up. Reads stored credentials, sends nothing."""
    return []
