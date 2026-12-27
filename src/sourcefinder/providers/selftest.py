"""Self-test on the user's own computer: how fast is a scan, how much does it find, what stops it?

Both search modes get the same products of one real shop. The test runs the app's own engine on
a separate database, so nothing of it appears in the user's scans. At the first block page of
a site it leaves that site alone for the rest of the test.

It writes a folder with ``report.txt``, ``products.csv`` and copies of some of the pages it saw,
and the same as one zip file. The copies show why something was not found or not readable.
"""

from __future__ import annotations

import csv
import logging
import threading
import time
import zipfile
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .. import __version__
from ..config import AppConfig, data_dir
from ..interfaces import (
    Blocked,
    CandidateProvider,
    InvalidResponse,
    ListingProvider,
    Matcher,
    QuotaExceeded,
)
from ..models import (
    Candidate,
    DataPolicy,
    Listing,
    MatchStatus,
    Partition,
    PartitionStatus,
    ResultQuery,
    ResultRow,
    ScanProgress,
    ScanState,
    SearchMode,
    Source,
    Usage,
)
from . import browser, create_candidate_providers, create_listing_provider
from .browser import AMAZON, EBAY, GOOGLE, Browser, LoadedPage

if TYPE_CHECKING:
    from ..engine import Controller

log = logging.getLogger(__name__)

DEFAULT_PRODUCTS = 40
#: Lens first: if Google blocks, the other mode can still be measured without it.
MODES = (SearchMode.IMAGE, SearchMode.CASCADE)
MODE_NAMES = {SearchMode.IMAGE: "Image Search", SearchMode.CASCADE: "Text First"}

_SITES = {"ebay": EBAY, "amazon_search": AMAZON, "google_lens": GOOGLE}
_SOURCES = {
    "amazon_search": "Amazon search",
    "amazon_page": "Amazon product page",
    "google_lens": "Google Lens",
    "demo_amazon": "Demo",
}
_POLL = 0.25
#: The connection may drop for a moment. After this the mode ends with what it has.
_PATIENCE = 180.0
#: Copies kept per kind of page, and as many again of pages without a result.
_COPIES = 3


@dataclass(slots=True)
class ModeResult:
    mode: SearchMode
    products: int = 0
    seconds: float = 0.0
    #: Fully searched, without the errors.
    finished: int = 0
    exact: int = 0
    review: int = 0
    not_found: int = 0
    errors: int = 0
    #: Left out because a site had blocked access or the test ended early.
    unsearched: int = 0
    pages: Counter[str] = field(default_factory=Counter)
    #: Where the exact matches came from.
    found_by: Counter[str] = field(default_factory=Counter)
    message: str = ""

    @property
    def per_hour(self) -> float:
        return self.finished / self.seconds * 3600 if self.seconds > 0 else 0.0


@dataclass(frozen=True, slots=True)
class Block:
    site: str
    mode: SearchMode
    #: Pages of this site since the test began, the block page included.
    pages: int
    seconds: float


@dataclass(slots=True)
class Report:
    shop: str
    started: datetime
    folder: Path
    archive: Path
    modes: list[ModeResult] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)
    #: Why there is nothing to compare, for the user. Empty if all went well.
    problem: str = ""
    cancelled: bool = False
    #: The content of ``report.txt``.
    text: str = ""


def run(
    shop: str,
    config: AppConfig,
    *,
    products: int = DEFAULT_PRODUCTS,
    demo: bool = False,
    progress: Callable[[str, float], None] | None = None,
    cancel: threading.Event | None = None,
) -> Report:
    """Run the test and return when it is over. Takes minutes, so call it in a worker thread.

    ``progress`` gets a line for the user and the finished share from 0 to 1, in the caller's
    thread. Raises ``ValueError`` for an empty shop or while a scan is using the browser.
    """
    if not (shop := shop.strip()):
        raise ValueError("Enter an eBay store address or seller name.")
    if not demo and browser.in_use():
        raise ValueError("Stop the running scan first. The test needs the browser for itself.")
    test = _SelfTest(shop, config, max(1, products), demo)
    return test.run(progress or (lambda *_: None), cancel or threading.Event())


class _SelfTest:
    def __init__(self, shop: str, config: AppConfig, products: int, demo: bool) -> None:
        started = datetime.now()
        folder = data_dir() / "selftest" / f"{started:%Y-%m-%d %H%M%S}"
        folder.mkdir(parents=True)
        self.report = Report(
            shop, started, folder, folder.parent / f"SourceFinder self-test {folder.name}.zip"
        )
        self.products = products
        self.demo = demo
        self._config = replace(
            config, search=replace(config.search, use_lens=True, searches_per_scan_limit=0)
        )
        self.sample: list[Listing] = []
        #: When the products of the running mode were handed over.
        self.began: float | None = None
        self._start = time.monotonic()
        self._mode = MODES[0]
        self._pages: Counter[str] = Counter()
        self._mode_pages: Counter[str] = Counter()
        self._last_page: dict[str, LoadedPage] = {}
        self._copies: Counter[str] = Counter()
        self._rows: dict[SearchMode, dict[str, ResultRow]] = {}
        self._notes: dict[tuple[SearchMode, str], str] = {}

    # --------------------------------------------------------------------- run

    def run(self, progress: Callable[[str, float], None], cancel: threading.Event) -> Report:
        from ..db import Store
        from ..engine import Components, Controller

        report = self.report
        database = report.folder / "test.db"
        controller = Controller(
            Store(database),
            self._config,
            Components(self._listings, self._candidates, self._matcher, lambda _: []),
        )
        try:
            for number, mode in enumerate(MODES):
                self._mode, self._mode_pages, self.began = mode, Counter(), None

                def show(state: ScanProgress, done: int = number, mode: SearchMode = mode) -> None:
                    searched = state.scanned + state.unsearched
                    text = f"{MODE_NAMES[mode]}: {searched} of {len(self.sample)} products"
                    share = searched / len(self.sample) if self.sample else 0.0
                    progress(
                        text if self.sample else "Reading the shop", (done + share) / len(MODES)
                    )

                report.modes.append(self._measure(controller, mode, show, cancel))
                if cancel.is_set() or not self.sample:
                    break
        finally:
            controller.shutdown(timeout=15.0)
            for suffix in ("", "-wal", "-shm"):
                try:
                    Path(f"{database}{suffix}").unlink(missing_ok=True)
                except OSError as exc:  # still held by a thread that is winding down
                    log.info("Test database not removed: %s", exc)
        report.cancelled = cancel.is_set()
        if not self.sample and not report.cancelled:
            report.problem = report.modes[0].message or "The shop shows no products."
        self._write()
        return report

    def _measure(
        self,
        controller: Controller,
        mode: SearchMode,
        show: Callable[[ScanProgress], None],
        cancel: threading.Event,
    ) -> ModeResult:
        (scan_id,) = controller.start([self.report.shop], demo=self.demo, mode=mode)
        waiting_since: float | None = None
        message = ""
        while (state := _state(controller, scan_id)).state.is_active:
            show(state)
            now = time.monotonic()
            waiting_since = (waiting_since or now) if state.state is ScanState.WAITING else None
            if cancel.is_set():
                message = "Cancelled"
            elif state.state is ScanState.PAUSED or (
                waiting_since and now - waiting_since > _PATIENCE
            ):
                message = state.message or "Stopped early"
            if message:
                controller.stop()
                while (state := _state(controller, scan_id)).state.is_active:
                    time.sleep(_POLL)
                break
            time.sleep(_POLL)
        ended = time.monotonic()

        result = ModeResult(mode, len(self.sample), message=message or state.message)
        result.seconds = ended - self.began if self.began is not None else 0.0
        result.pages = self._mode_pages
        rows = controller.results(ResultQuery((scan_id,)), 0, len(self.sample) + 1)
        self._rows[mode] = {row.listing_id: row for row in rows}
        counts = Counter(row.status for row in rows)
        result.exact, result.review = counts[MatchStatus.EXACT], counts[MatchStatus.REVIEW]
        result.errors = counts[MatchStatus.ERROR]
        result.finished = state.scanned - result.errors
        result.not_found = max(0, result.finished - result.exact - result.review)
        result.unsearched = max(0, result.products - state.scanned)
        for row in rows:
            detail = controller.detail(scan_id, row.listing_id)
            if detail is None:
                continue
            found = detail.result.candidate
            if found is not None and row.status is MatchStatus.EXACT:
                result.found_by[_SOURCES.get(found.source, found.source)] += 1
            notes = [row.error or "", found.title if found else ""]
            notes += [f"{e.name}: {e.detail}" for e in detail.result.evidence if e.detail]
            self._notes[mode, row.listing_id] = " | ".join(filter(None, notes))
        return result

    # ------------------------------------------------------------ engine parts

    def _listings(self, source: Source, config: AppConfig) -> ListingProvider:
        pages: Browser | None = None
        if source is Source.EBAY:
            pages = browser.acquire(config)
            pages.observer = self._seen
        return _SampleProvider(self, create_listing_provider(source, config), pages)

    def _candidates(self, source: Source, config: AppConfig) -> list[CandidateProvider]:
        return [_WatchedSearch(self, p) for p in create_candidate_providers(source, config)]

    def _matcher(self, source: Source, config: AppConfig) -> Matcher:
        from ..matching import create_matcher

        if source is Source.DEMO:
            from .demo import DemoImageFetcher

            return create_matcher(config, DemoImageFetcher())
        return create_matcher(config)

    async def guard[T](self, provider: str, request: Callable[[], Awaitable[T]]) -> T:
        """Run a provider's request. After a block page the site is not asked again."""
        site = _SITES.get(provider, provider)
        if any(b.site == site for b in self.report.blocks):
            raise QuotaExceeded(f"{site} blocked access earlier in this test.")
        try:
            result = await request()
        except Blocked as exc:
            site = exc.site  # a result of Google Lens may have led to Amazon
            if not any(b.site == site for b in self.report.blocks):
                since = time.monotonic() - self._start
                block = Block(site, self._mode, self._pages[site], since)
                self.report.blocks.append(block)
            raise QuotaExceeded(f"{site} blocked access.") from exc
        except InvalidResponse:
            self._keep_last(site, "unreadable")
            raise
        if not result:
            self._keep_last(site, "nothing found")
        return result

    # ------------------------------------------------------------------- pages

    def _seen(self, site: str, page: LoadedPage, blocked: bool) -> None:
        self._pages[site] += 1
        self._mode_pages[site] += 1
        self._last_page[site] = page
        path = urlsplit(page.url).path
        kind = "item" if "/itm/" in path else "shop" if site == EBAY else "search"
        self._keep(site, "blocked" if blocked else kind, page)

    def _keep_last(self, site: str, kind: str) -> None:
        if (page := self._last_page.get(site)) is not None:
            self._keep(site, kind, page)

    def _keep(self, site: str, kind: str, page: LoadedPage) -> None:
        name = f"{site} {kind}"
        if self._copies[name] >= _COPIES:
            return
        self._copies[name] += 1
        folder = self.report.folder / "pages"
        folder.mkdir(exist_ok=True)
        head = f"<!-- HTTP {page.status} {page.url.replace('--', '%2D%2D')} -->\n"
        path = folder / f"{name} {self._copies[name]}.html"
        path.write_text(head + page.html, "utf-8", errors="replace")

    # ------------------------------------------------------------------ report

    def _write(self) -> None:
        report = self.report
        report.text = _text(report, self._rows, self.demo)
        (report.folder / "report.txt").write_text(report.text, "utf-8")
        with open(report.folder / "products.csv", "w", encoding="utf-8-sig", newline="") as file:
            table = csv.writer(file, delimiter=";")
            table.writerow(
                ["eBay title", "eBay link"]
                + [f"{MODE_NAMES[m]} {what}" for m in MODES for what in ("result", "link", "note")]
            )
            for item in self.sample:
                cells = [item.title, item.url]
                for mode in MODES:
                    row = self._rows.get(mode, {}).get(item.listing_id)
                    cells += (
                        [
                            row.status.label,
                            row.amazon_url or "",
                            self._notes.get((mode, item.listing_id), ""),
                        ]
                        if row
                        else ["Not searched", "", ""]
                    )
                table.writerow([_plain(cell) for cell in cells])
        with zipfile.ZipFile(report.archive, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(report.folder.rglob("*")):
                if path.suffix in (".txt", ".csv", ".html"):
                    archive.write(path, path.relative_to(report.folder))


def _state(controller: Controller, scan_id: int) -> ScanProgress:
    state = controller.progress([scan_id])
    assert state is not None
    return state


class _SampleProvider:
    """Hands the same few products of the shop to every mode."""

    def __init__(self, test: _SelfTest, inner: ListingProvider, pages: Browser | None) -> None:
        self._test, self._inner, self._pages = test, inner, pages
        self.name = inner.name
        self.concurrency = inner.concurrency
        self.enrich_batch_size = inner.enrich_batch_size

    async def resolve_seller(self, text: str) -> str:
        if self._test.sample:
            return "sample"
        return await self._test.guard(self.name, lambda: self._inner.resolve_seller(text))

    async def discover(
        self, seller: str, resume: Sequence[Partition] = ()
    ) -> AsyncIterator[tuple[list[Listing], Partition]]:
        if not self._test.sample:
            self._test.sample = await self._test.guard(self.name, lambda: self._draw(seller))
        sample = self._test.sample
        self._test.began = time.monotonic()
        count = len(sample)
        yield (
            list(sample),
            Partition("sample", PartitionStatus.COMPLETE, expected=count, retrieved=count),
        )

    async def _draw(self, seller: str) -> list[Listing]:
        """Products spread evenly over the first page, because neighbors are often alike."""
        found: dict[str, Listing] = {}
        pages = self._inner.discover(seller)
        try:
            async for listings, _ in pages:
                found.update((item.listing_id, item) for item in listings)
                if len(found) >= self._test.products:
                    break
        finally:
            if (close := getattr(pages, "aclose", None)) is not None:
                await close()
        items = list(found.values())
        count = min(self._test.products, len(items))
        return [items[i * len(items) // count] for i in range(count)]

    async def enrich(self, listings: Sequence[Listing]) -> list[Listing]:
        return await self._test.guard(self.name, lambda: self._inner.enrich(listings))

    def usage(self) -> Usage:
        return self._inner.usage()

    def policy(self) -> DataPolicy:
        return self._inner.policy()

    async def aclose(self) -> None:
        await self._inner.aclose()
        if self._pages is not None:
            await browser.release(self._pages)


class _WatchedSearch:
    """A search provider that reports blocks to the test and whose answers are not reused."""

    def __init__(self, test: _SelfTest, inner: CandidateProvider) -> None:
        self._test, self._inner = test, inner
        self.name = inner.name
        self.concurrency = inner.concurrency
        self.capabilities = inner.capabilities
        self.identifier_batch_size = inner.identifier_batch_size

    async def by_identifiers(self, codes: Sequence[str]) -> list[Candidate]:
        return await self._test.guard(self.name, lambda: self._inner.by_identifiers(codes))

    async def by_keywords(self, query: str, limit: int = 10) -> list[Candidate]:
        return await self._test.guard(self.name, lambda: self._inner.by_keywords(query, limit))

    async def by_image(self, image_url: str) -> list[Candidate]:
        return await self._test.guard(self.name, lambda: self._inner.by_image(image_url))

    async def by_product(self, asin: str) -> list[Candidate]:
        return await self._test.guard(self.name, lambda: self._inner.by_product(asin))

    def usage(self) -> Usage:
        return self._inner.usage()

    def policy(self) -> DataPolicy:
        # An answer from the first mode would make the second one look faster than it is.
        return DataPolicy(may_persist=False)

    async def aclose(self) -> None:
        await self._inner.aclose()


# -------------------------------------------------------------------------------- report text


def _plain(cell: str) -> str:
    """Spreadsheets run cells that start like a formula. Titles come from strangers."""
    return "'" + cell if cell.startswith(("=", "+", "-", "@", "\t", "\r")) else cell


def _duration(seconds: float) -> str:
    return f"{seconds:.0f} s" if seconds < 90 else f"{seconds / 60:.0f} min"


def _text(report: Report, rows: dict[SearchMode, dict[str, ResultRow]], demo: bool) -> str:
    lines = [
        f"SourceFinder {__version__} self-test, {report.started:%Y-%m-%d %H:%M}",
        f"Shop: {report.shop}",
    ]
    if report.problem:
        lines += ["", f"The test could not start: {report.problem}"]
    elif report.modes:
        lines += [
            f"{report.modes[0].products} products, the same ones in every mode",
            *(["Demo data: invented products, answered at once. No real site was used."] * demo),
            "",
            *_table(report.modes),
            *(f"{MODE_NAMES[m.mode]}: {m.message}" for m in report.modes if m.message),
            "",
            *_agreement(rows),
        ]
    if report.cancelled:
        lines += ["", "The test was cancelled before it was finished."]
    lines += ["", "Blocks"]
    lines += [
        f"  {b.site} showed a block page after {b.pages} pages, {_duration(b.seconds)} after the "
        f"start ({MODE_NAMES[b.mode]}). The test did not open {b.site} again."
        for b in report.blocks
    ] or ["  None in this test. A longer scan can still be blocked."]
    lines += [
        "",
        "How to read this",
        "  Exact and Review are the app's own judgement. Nobody has checked the links.",
        "  A small sample gives a rough idea only, and other shops can turn out differently.",
        "  products.csv lists every product, the folder pages holds copies of some of the pages",
        "  the test saw. Such pages can name the region of your internet connection.",
    ]
    return "\n".join(lines) + "\n"


def _table(modes: list[ModeResult]) -> list[str]:
    def share(part: int, m: ModeResult) -> str:
        return f"{part} ({part / m.finished:.0%})" if m.finished else str(part)

    def listed(counts: Counter[str]) -> str:
        return ", ".join(f"{name} {n}" for name, n in counts.most_common()) or "-"

    table: list[tuple[str, Callable[[ModeResult], str]]] = [
        ("", lambda m: MODE_NAMES[m.mode]),
        ("Products searched", lambda m: f"{m.finished} of {m.products}"),
        ("Exact matches", lambda m: share(m.exact, m)),
        ("Review required", lambda m: share(m.review, m)),
        ("Not found", lambda m: share(m.not_found, m)),
        ("Errors", lambda m: str(m.errors)),
        ("Left out", lambda m: str(m.unsearched)),
        ("Time", lambda m: _duration(m.seconds)),
        ("Products per hour", lambda m: f"{m.per_hour:.0f}"),
        ("Exact matches found by", lambda m: listed(m.found_by)),
        ("Pages opened", lambda m: listed(m.pages)),
    ]
    cells = [[name, *(read(m) for m in modes)] for name, read in table]
    widths = [max(len(row[i]) for row in cells) for i in range(len(modes))]
    return [
        "  ".join([*(c.ljust(w) for c, w in zip(row, widths, strict=False)), row[-1]]).rstrip()
        for row in cells
    ]


def _agreement(rows: dict[SearchMode, dict[str, ResultRow]]) -> list[str]:
    """Where both modes are certain, they should name the same product."""
    one, two = (rows.get(mode, {}) for mode in MODES)
    both = [
        (row.asin, two[key].asin)
        for key, row in one.items()
        if key in two and row.status is two[key].status is MatchStatus.EXACT
    ]
    same = sum(a == b for a, b in both)
    return [
        f"Exact in both modes: {len(both)} products, {same} with the same Amazon link and "
        f"{len(both) - same} with different ones"
    ]
