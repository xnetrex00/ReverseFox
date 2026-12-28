"""Interfaces between the parts of the app, and the errors that cross them."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .config import AppConfig
from .models import (
    Candidate,
    DataPolicy,
    Decision,
    ExportFormat,
    ExportReport,
    Listing,
    MatchJob,
    MatchResult,
    Partition,
    ProviderStatus,
    QueueReport,
    ResultQuery,
    ResultRow,
    ReviewItem,
    ScanProgress,
    ScanSummary,
    SearchMode,
    Usage,
)

# --------------------------------------------------------------------------- errors


class ProviderError(Exception):
    """Base of everything a provider may raise. The message is shown to the user."""


class RateLimited(ProviderError):
    """Too many requests. The engine waits and repeats the call, or skips a long wait."""

    def __init__(self, retry_after: float, message: str = "") -> None:
        super().__init__(message or f"Rate limited, retry in {retry_after:.0f} s")
        self.retry_after = max(0.0, float(retry_after))


class AuthError(ProviderError):
    """Credentials are missing rights, wrong or expired. The user has to act."""


class QuotaExceeded(ProviderError):
    """The quota is used up. Candidate search ends for this scan; listings stay open."""

    def __init__(self, message: str = "Quota used up", resets_at: datetime | None = None) -> None:
        super().__init__(message)
        self.resets_at = resets_at


class ProviderUnavailable(ProviderError):
    """Network failure or timeout. The engine retries with backoff."""


class PageFailed(ProviderUnavailable):
    """The site answers, but with an error page.

    That may be because of this one request: after a few tries the engine goes on with the next
    one, while a dead line would hold back all of them.
    """


class Offline(ProviderUnavailable):
    """This computer has no connection. Trying again costs the site nothing."""


class Blocked(ProviderError):
    """The site shows a CAPTCHA or refuses access. Never worked around.

    The engine leaves the provider alone for ``retry_after`` seconds, longer each time it
    happens again, and carries on with work that does not need it. ``answered`` tells whether
    the user has dealt with the site's question meanwhile, without asking the site: then the wait
    is over. ``asks`` is False if there is no question, so the user can do nothing but wait.
    """

    def __init__(
        self,
        site: str,
        message: str = "",
        retry_after: float = 1800,
        answered: Callable[[], Awaitable[bool]] | None = None,
        asks: bool = True,
    ) -> None:
        super().__init__(message or f"{site} asks for a CAPTCHA or refuses access.")
        self.site = site
        self.retry_after = retry_after
        self.asks = asks
        self.answered = answered


class InvalidResponse(ProviderError):
    """The provider answered with something that cannot be read."""


class NotConfigured(ProviderError):
    """Required credentials or settings are absent."""


class SellerNotFound(ProviderError):
    """The input does not lead to a store (unknown seller, no such file)."""


# --------------------------------------------------------------------------- providers

CAP_IDENTIFIER = "identifier"
CAP_KEYWORD = "keyword"
CAP_IMAGE = "image"
CAP_PRODUCT = "product"


@runtime_checkable
class ListingProvider(Protocol):
    """Delivers the active listings of one seller.

    One instance serves one scan. It is created and used on the engine's event loop.
    Providers pace themselves for short waits and raise ``RateLimited`` for longer ones.
    They do not retry: the engine owns retry, backoff and user limits.
    """

    name: str
    #: How many calls may run at the same time. A browser with one page has 1.
    concurrency: int
    #: How many listings ``enrich`` accepts in one call.
    enrich_batch_size: int

    async def resolve_seller(self, text: str) -> str:
        """Turn user input into the reference that ``discover`` needs.

        Store address: the seller name. CSV: the absolute path. The engine stores the reference
        for resuming.
        """
        ...

    def discover(
        self, seller: str, resume: Sequence[Partition] = ()
    ) -> AsyncIterator[tuple[list[Listing], Partition]]:
        """Yield pages of listings with the state of their partition after that page.

        The engine stores a page and its partition in one transaction. After a restart it
        passes every stored partition as ``resume``; skip COMPLETE, TRUNCATED and SPLIT ones
        and continue PENDING and FAILED ones from ``cursor``. ``([], partition)`` announces
        a partition or a status change without listings. If the call raises, the engine
        calls ``discover`` again with the partitions stored so far.
        """
        ...

    async def enrich(self, listings: Sequence[Listing]) -> list[Listing]:
        """Add identifiers and attributes. Same length and order as the input.

        A listing without details (ended, not found) comes back unchanged.
        """
        ...

    def usage(self) -> Usage: ...

    def policy(self) -> DataPolicy: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class CandidateProvider(Protocol):
    """Finds Amazon.de products. Only the methods named in ``capabilities`` are called."""

    name: str
    #: How many calls may run at the same time. A browser with one page has 1.
    concurrency: int
    capabilities: frozenset[str]
    #: How many codes ``by_identifiers`` accepts in one call.
    identifier_batch_size: int

    async def by_identifiers(self, codes: Sequence[str]) -> list[Candidate]:
        """Look up GTINs of several listings at once. Codes come as 14 digits.

        The engine assigns candidates to listings through ``Candidate.gtins``.
        """
        ...

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]: ...

    async def by_image(self, image_url: str) -> list[Candidate]: ...

    async def by_product(self, asin: str) -> list[Candidate]:
        """What the product's own page says about it, then its other sizes, colours and packs."""
        ...

    def usage(self) -> Usage: ...

    def policy(self) -> DataPolicy: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class HidesResults(Protocol):
    """A picture search that shows products without saying which ones. Finding out costs a page."""

    def unopened(self, image_url: str) -> bool:
        """Whether ``by_image`` has left such products for ``more_by_image``."""
        ...

    async def more_by_image(self, image_url: str) -> list[Candidate]:
        """The next one of them. Empty if none was left or none is a product of Amazon.de."""
        ...


@runtime_checkable
class ImageFetcher(Protocol):
    """Delivers image bytes. Demo mode swaps in one that needs no network."""

    async def fetch(self, url: str) -> bytes | None:
        """Return the image, or None if it is missing, too large or not an image."""
        ...

    async def aclose(self) -> None: ...


# --------------------------------------------------------------------------- matching


@runtime_checkable
class Matcher(Protocol):
    #: Changes whenever scoring changes, so the engine does not reuse outdated results.
    version: str

    def identifiers(self, listing: Listing) -> list[str]:
        """The listing's trustworthy GTINs as 14 digits (see ``identifiers.normalize_gtin``).

        Only these are looked up, so junk such as "Nicht zutreffend" costs nothing.
        """
        ...

    def queries(self, listing: Listing) -> list[str]:
        """Amazon search queries, best first. The engine stops as soon as one succeeds."""
        ...

    async def prepare(self, listing: Listing, candidates: Sequence[Candidate]) -> Any:
        """Download and decode images on the engine's loop. Never raises for a bad image."""
        ...

    def match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
        """Decide a batch, same order as ``jobs``. Called from one worker thread.

        Each job carries every candidate collected so far for its listing, also the ones that
        clearly do not fit: ambiguous variants and mistyped codes show only in comparison.
        """
        ...

    def close(self) -> None:
        """Free pictures and the image model. Called when no scan is left to run."""
        ...


# --------------------------------------------------------------------------- app control

ProgressCallback = Callable[[ScanProgress], None]


@runtime_checkable
class ScanController(Protocol):
    """What the UI uses. Every method is synchronous and may be called from any thread.

    Commands post to the engine thread, return at once and report through ``subscribe``.
    Queries read the database. ``scan_ids=None`` means the latest scan of every store, without
    demo scans.
    """

    # commands
    def start(
        self,
        inputs: Sequence[str],
        *,
        demo: bool = False,
        mode: SearchMode = SearchMode.CASCADE,
        full: bool = False,
    ) -> list[int]:
        """Queue one scan per input and return their ids. They run one after another.

        A scan started while others are running or waiting joins their queue. If the current one
        is paused, the new ones run first and it goes on after them. An input is a
        store address, a profile address, a seller name or the path of a .csv file. ValueError
        if it is empty.

        If the store was scanned before, only new and changed listings are searched, and the
        results of the others are taken over. ``full`` searches everything again. The user's
        decisions hold either way.
        """
        ...

    def pause(self) -> None: ...

    def resume(self, scan_ids: Sequence[int] | None = None) -> None:
        """Continue the paused run, or queue stopped, interrupted or failed scans again.

        Queued scans run in the order in which they were created, whatever the order here. If
        another scan is paused, the ones named here run first and it goes on after them.
        While the engine waits for a blocked site, this makes it try again right away.
        """
        ...

    def stop(self) -> None:
        """End the running scan and drop queued ones. Progress stays; resume works later."""
        ...

    def drop(self, scan_id: int) -> None:
        """Take a queued scan out of the queue. It is deleted unless it has products already."""
        ...

    def retry_failed(self, scan_id: int) -> int:
        """Search again for listings with status ERROR and for those not searched so far.

        Listings the user has decided on are left alone. Returns how many are queued.
        """
        ...

    def approve(self, listing_id: str, asin: str) -> None:
        """Mark one of the result's candidates as correct. ValueError for any other ASIN."""
        ...

    def reject(self, listing_id: str, asin: str) -> None: ...

    def assign(self, listing_id: str, link: str) -> None:
        """Approve a product the user found: an Amazon.de product link or a bare ASIN.

        Survives restarts and rescans like ``approve``. ValueError, with a message for the
        user, if ``link`` is neither. The row's ``amazon_title`` stays None.
        """
        ...

    def skip(self, listing_id: str) -> None:
        """The user found nothing that fits. The row becomes REJECTED and leaves OPEN."""
        ...

    def clear_decision(self, listing_id: str) -> None:
        """Undo approve, reject, assign and skip."""
        ...

    def decide_all(
        self, scan_ids: Sequence[int] | None, decision: Decision, before: float
    ) -> tuple[int, float]:
        """Approve or skip every result in REVIEW that was there at ``before`` (``time.time``).

        Returns how many, and the key that ``undo_all`` needs.
        """
        ...

    def undo_all(self, key: float) -> int:
        """Undo one ``decide_all``. Later decisions on single results stay."""
        ...

    def remove(self, scan_id: int) -> None:
        """Delete a scan that is not active. ValueError if it is."""
        ...

    def apply_config(self, config: AppConfig) -> None:
        """Use new settings from the next scan or resume on."""
        ...

    # queries
    def scans(self) -> list[ScanSummary]: ...

    def progress(self, scan_ids: Sequence[int] | None = None) -> ScanProgress | None:
        """Counts added up over the scans; ``unique_links`` is deduplicated across them."""
        ...

    def queue_report(self) -> QueueReport | None:
        """The current or last queue. None if nothing has run since the app was started."""
        ...

    def partitions(self, scan_id: int) -> list[Partition]: ...

    def results(self, query: ResultQuery, offset: int = 0, limit: int = 200) -> list[ResultRow]: ...

    def result_count(self, query: ResultQuery) -> int: ...

    def detail(self, scan_id: int, listing_id: str) -> ReviewItem | None: ...

    def links(self, scan_ids: Sequence[int] | None = None) -> list[str]:
        """Canonical, unique links of exact and approved matches, in the order found."""
        ...

    def export(
        self,
        path: str | Path,
        fmt: ExportFormat = ExportFormat.CSV,
        header: bool = False,
        scan_ids: Sequence[int] | None = None,
        only_new: bool = False,
    ) -> ExportReport:
        """Write the links to a file and remember them as exported.

        ``only_new`` leaves out links that an export of another scan contained. ValueError if
        none is left; then no file is written.
        """
        ...

    def usage(self) -> list[Usage]:
        """Consumption per provider: today's requests and tokens, and what is left."""
        ...

    def provider_status(self) -> list[ProviderStatus]: ...

    # events
    def subscribe(self, callback: ProgressCallback) -> Callable[[], None]:
        """Get the active scan's progress, at most 5 times a second plus state changes.

        Returns the unsubscribe function. The callback runs on the engine thread: hand the
        value to Qt through a signal.
        """
        ...

    def shutdown(self, timeout: float = 5.0) -> None:
        """Checkpoint and stop the engine. Call it when the window closes."""
        ...
