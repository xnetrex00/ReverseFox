"""Shared data types. Qt-free, I/O-free, immutable.

Every part of the app (providers, matching, engine, UI) talks in these types.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class Source(StrEnum):
    """Where the listings of a scan come from."""

    #: A store address or seller name. The app reads the store in a local browser.
    EBAY = "ebay"
    CSV = "csv"
    DEMO = "demo"


class SearchMode(StrEnum):
    """How a scan looks for the Amazon product. Every candidate is verified either way."""

    #: Codes first, then keywords, then the picture.
    CASCADE = "cascade"
    #: Only a reverse image search with the address of the eBay picture.
    IMAGE = "image"


class MatchStatus(StrEnum):
    EXACT = "exact"
    REVIEW = "review"
    NOT_FOUND = "not_found"
    ERROR = "error"

    @property
    def label(self) -> str:
        return _STATUS_LABELS[self]


_STATUS_LABELS = {
    MatchStatus.EXACT: "Exact Match",
    MatchStatus.REVIEW: "Review Required",
    MatchStatus.NOT_FOUND: "Not Found",
    MatchStatus.ERROR: "Error",
}


class Verdict(StrEnum):
    SUPPORT = "support"
    NEUTRAL = "neutral"
    CONFLICT = "conflict"


class Decision(StrEnum):
    """What the user decided by hand about a result."""

    NONE = "none"
    APPROVED = "approved"
    REJECTED = "rejected"


class PartitionStatus(StrEnum):
    PENDING = "pending"
    COMPLETE = "complete"
    #: The provider's result limit cut this partition off. Some listings are missing.
    TRUNCATED = "truncated"
    FAILED = "failed"
    #: Replaced by smaller child partitions, which are tracked on their own.
    SPLIT = "split"


class ScanState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    #: Nothing to do until a site or the connection is back. Continues by itself;
    #: ``resume`` ends the wait early.
    WAITING = "waiting"
    STOPPED = "stopped"
    #: The app closed or crashed during the scan. Can be resumed.
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    FAILED = "failed"

    @property
    def is_active(self) -> bool:
        return self in (ScanState.QUEUED, ScanState.RUNNING, ScanState.PAUSED, ScanState.WAITING)

    @property
    def is_resumable(self) -> bool:
        return self in (
            ScanState.PAUSED,
            ScanState.STOPPED,
            ScanState.INTERRUPTED,
            ScanState.FAILED,
        )


class ExportFormat(StrEnum):
    CSV = "csv"
    TXT = "txt"
    #: One bare ASIN per line.
    ASIN = "asin"


#: Attribute of a listing that offers several versions without saying which one is meant.
VERSIONS = "Variationen"
#: Value of that attribute if the product's own page offers no other version.
ONE_VERSION = "nur diese"


@dataclass(frozen=True, slots=True)
class Listing:
    """One purchasable eBay offer.

    ``listing_id`` is unique per variation: if a source tells variations of one listing apart,
    each of them is a Listing of its own.
    """

    listing_id: str
    seller: str
    title: str
    url: str = ""
    image_urls: tuple[str, ...] = ()
    #: EAN, UPC and GTIN values as the source gives them. Validate before trusting them.
    gtins: tuple[str, ...] = ()
    brand: str | None = None
    mpn: str | None = None
    model: str | None = None
    description: str | None = None
    attributes: Mapping[str, str] = field(default_factory=dict)
    color: str | None = None
    size: str | None = None
    dimensions: str | None = None
    #: Units in the pack (a 10-pack is 10). Never the stock level. None when unknown.
    quantity: int | None = None
    variation_id: str | None = None
    category_id: str | None = None
    category: str | None = None
    price: float | None = None
    currency: str | None = None
    #: True once the provider's detail data (identifiers, attributes) has been merged in.
    enriched: bool = False


@dataclass(frozen=True, slots=True)
class Candidate:
    """One Amazon.de product that might be the listing's product."""

    asin: str
    title: str = ""
    image_urls: tuple[str, ...] = ()
    #: All codes the provider lists for this ASIN. Must include the code it was found by.
    gtins: tuple[str, ...] = ()
    brand: str | None = None
    mpn: str | None = None
    model: str | None = None
    attributes: Mapping[str, str] = field(default_factory=dict)
    color: str | None = None
    size: str | None = None
    dimensions: str | None = None
    #: Units in the pack. None when unknown.
    quantity: int | None = None
    category: str | None = None
    parent_asin: str | None = None
    #: Name of the provider that delivered it.
    source: str = ""
    #: An image search showed it for the listing's picture.
    by_picture: bool = False


@dataclass(frozen=True, slots=True)
class Evidence:
    """One reason for or against a match, shown to the user as written."""

    name: str
    score: float | None = None
    verdict: Verdict = Verdict.NEUTRAL
    detail: str = ""


@dataclass(frozen=True, slots=True)
class MatchResult:
    listing_id: str
    status: MatchStatus
    #: 0..100
    confidence: float = 0.0
    candidate: Candidate | None = None
    evidence: tuple[Evidence, ...] = ()
    #: Other plausible candidates, best first. The user can approve one of these instead.
    alternatives: tuple[Candidate, ...] = ()
    #: Set for ERROR.
    error: str | None = None
    #: ASIN whose own page could still make this an exact match. Not stored.
    look_at: str | None = None
    #: The listing's own page on eBay could settle what is still open. Not stored.
    ask_listing: bool = False


@dataclass(frozen=True, slots=True)
class MatchJob:
    """Input of ``Matcher.match_batch``."""

    listing: Listing
    candidates: tuple[Candidate, ...]
    #: Whatever ``Matcher.prepare`` returned for this listing (downloaded images, hashes).
    prepared: Any = None


@dataclass(frozen=True, slots=True)
class Usage:
    """What a provider object has consumed since it was created, and what is left."""

    provider: str
    requests: int = 0
    #: Credits, for providers that count them.
    tokens: int = 0
    tokens_left: int | None = None
    limit: int | None = None
    resets_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DataPolicy:
    """How long the provider's terms allow its data to be kept."""

    may_persist: bool = True
    #: None means no limit is stated.
    max_age_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class Partition:
    """One slice of a store's catalogue (for example one category or price range)."""

    key: str
    status: PartitionStatus = PartitionStatus.PENDING
    #: Number of listings the provider reports for this slice, if it says.
    expected: int | None = None
    retrieved: int = 0
    #: Opaque position from which the provider can continue inside this partition.
    cursor: str | None = None
    parent: str | None = None
    detail: str = ""


class Issue(StrEnum):
    """Machine-readable reason behind ``ScanProgress.message``."""

    AUTH = "auth"
    QUOTA = "quota"
    NOT_CONFIGURED = "not_configured"
    RATE_LIMITED = "rate_limited"
    OFFLINE = "offline"
    #: A site shows a CAPTCHA or refuses access. The engine tries again later.
    BLOCKED = "blocked"
    INVALID_STORE = "invalid_store"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ScanProgress:
    """State of one scan, or of several added up (then ``scan_id`` is the active one)."""

    scan_id: int
    state: ScanState
    seller: str = ""
    demo: bool = False
    discovered: int = 0
    #: Finished listings. Those counted in ``unsearched`` are not part of it.
    scanned: int = 0
    matches: int = 0
    review: int = 0
    errors: int = 0
    #: Listings put back because a site was not available. The engine searches them later in
    #: the scan; if some are left at the end, ``retry_failed`` does.
    unsearched: int = 0
    unique_links: int = 0
    eta_seconds: float | None = None
    #: True once every page of the store has been read, so ``discovered`` is final.
    discovery_done: bool = False
    #: False when a provider limit kept part of the store out of reach. None while unknown.
    coverage_complete: bool | None = None
    message: str = ""
    #: None while all is well. In state RUNNING one site is out of reach and the rest goes on;
    #: in WAITING the engine continues by itself; in PAUSED or FAILED the user has to act and
    #: press Resume.
    issue: Issue | None = None
    #: When the engine tries again by itself. None if it does not have to, or not without help.
    resumes_at: datetime | None = None
    #: Listings that are unchanged since an earlier scan, whose results were taken over.
    reused: int = 0
    #: Unique links that no export of an earlier scan contained.
    new_links: int = 0
    #: Searched listings without a certain match that eBay's own page, Google or another search
    #: may still settle. They have a result already. The engine looks at them again as far as
    #: these sites let it; if some are left at the end, ``retry_failed`` goes on with them.
    second_look: int = 0


@dataclass(frozen=True, slots=True)
class ScanSummary:
    """One per scanned store, newest first."""

    scan_id: int
    source: Source
    input_text: str
    #: Seller name or CSV file name.
    label: str
    demo: bool
    created_at: datetime
    updated_at: datetime
    progress: ScanProgress
    mode: SearchMode = SearchMode.CASCADE
    #: True once a newer scan of the same store replaces this one. Not part of "every scan".
    outdated: bool = False


class ResultView(StrEnum):
    ALL = "all"
    #: Exactly the rows that are exported: exact or approved, and not rejected.
    LINKS = "links"
    #: REVIEW without a decision.
    REVIEW = "review"
    #: REVIEW and NOT_FOUND without a decision: what the user can still settle by hand.
    OPEN = "open"
    #: Searched without success.
    NOT_FOUND = "not_found"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class ResultQuery:
    #: None means the latest scan of every store, without demo scans.
    scan_ids: tuple[int, ...] | None = None
    view: ResultView = ResultView.ALL
    text: str = ""
    #: "order" (as they were found) or "confidence".
    sort: str = "order"
    descending: bool = False


@dataclass(frozen=True, slots=True)
class ResultRow:
    """One row of the results table, without image or description payload."""

    #: Stable and ascending: new results get higher ids, so in "order" the table grows at
    #: the end only.
    row_id: int
    scan_id: int
    listing_id: str
    ebay_title: str
    ebay_url: str
    asin: str | None
    amazon_title: str | None
    #: Canonical /dp/ URL.
    amazon_url: str | None
    confidence: float
    status: MatchStatus
    decision: Decision
    error: str | None = None
    #: False if no search took place so far, so NOT_FOUND says nothing yet.
    searched: bool = True


@dataclass(frozen=True, slots=True)
class ReviewItem:
    """Everything the review panel needs for one listing."""

    row: ResultRow
    listing: Listing
    #: ``result.candidate`` is the proposed product, ``result.alternatives`` the others.
    result: MatchResult


@dataclass(frozen=True, slots=True)
class ProviderStatus:
    provider: str
    #: "ebay", "amazon" or "visual"
    role: str
    configured: bool
    message: str = ""


@dataclass(frozen=True, slots=True)
class ExportReport:
    path: str
    #: Rows written.
    count: int
    #: Results left out because their ASIN is already in the file.
    duplicates: int = 0
    #: Results left out because they still need a review.
    pending_review: int = 0
    #: Links left out because an earlier scan's export contained them.
    exported_before: int = 0


@dataclass(frozen=True, slots=True)
class QueueReport:
    """How the current queue stands, or how the last one ended."""

    #: The queue's first scan.
    queue_id: int
    #: Every scan of the queue in the order they were entered, demo scans included.
    scan_ids: tuple[int, ...] = ()
    #: The CSV file written so far. None if there is none.
    path: str | None = None
    #: Links in that file.
    links: int = 0
    #: Why the file could not be saved. Empty if all is well.
    error: str = ""
    #: None while the queue is still running. A queue the user stops never gets a time.
    finished_at: datetime | None = None
