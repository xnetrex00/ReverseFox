"""The engine's thread and the scan queue: the app's implementation of ``ScanController``."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, replace
from pathlib import Path

from ..config import AppConfig
from ..db.reuse import rules_of
from ..db.store import ScanRecord, Store
from ..export import write_links
from ..identifiers import amazon_url, asin_from_url, normalize_asin
from ..interfaces import (
    AuthError,
    CandidateProvider,
    ListingProvider,
    Matcher,
    NotConfigured,
    ProgressCallback,
    ProviderError,
)
from ..models import (
    Decision,
    ExportFormat,
    ExportReport,
    Issue,
    Partition,
    ProviderStatus,
    QueueReport,
    ResultQuery,
    ResultRow,
    ReviewItem,
    ScanProgress,
    ScanState,
    ScanSummary,
    SearchMode,
    Source,
    Usage,
)
from .awake import Awake
from .gate import Outage
from .queue_file import QueueFile
from .recheck import recheck
from .scan import Outcome, ScanRun

log = logging.getLogger(__name__)

#: How often the CSV of a running queue is brought up to date.
_SAVE_EVERY = 300.0


@dataclass(frozen=True, slots=True)
class Components:
    """How the engine gets its parts. Called anew for every run, so new settings apply."""

    listing_provider: Callable[[Source, AppConfig], ListingProvider]
    candidate_providers: Callable[[Source, AppConfig], list[CandidateProvider]]
    matcher: Callable[[Source, AppConfig], Matcher]
    provider_status: Callable[[AppConfig], list[ProviderStatus]]


class Controller:
    """Runs queued scans one after another on an event loop in its own thread."""

    def __init__(
        self,
        store: Store,
        config: AppConfig,
        components: Components,
        csv_folder: Path | None = None,
    ) -> None:
        """``csv_folder`` is where queues save their links unless the settings name a folder.

        Without it nothing is saved automatically.
        """
        self._store = store
        self._config = config
        self._components = components
        self._callbacks: list[ProgressCallback] = []
        self._callback_lock = threading.Lock()
        self._last_usage: dict[str, Usage] = {}
        #: What only the running scan knows: waits, blocks and the time estimate.
        self._live: ScanProgress | None = None
        #: Counts of scans at rest, so that a long history does not slow the window down.
        self._at_rest: dict[int, tuple[object, ScanProgress]] = {}
        self._csv_folder = csv_folder
        #: The current queue. Stays after its end, for the report.
        self._file: QueueFile | None = None

        # Everything below is touched by the engine thread only.
        self._queue: deque[int] = deque()
        #: The scan that is running, until its final state is stored.
        self._current: int | None = None
        self._run: ScanRun | None = None
        self._run_task: asyncio.Task[Outcome] | None = None
        self._stop_state = ScanState.STOPPED
        #: Set while the queue waits for the user after a scan was suspended.
        self._held = False
        #: Whether the user has ended the run that is being wound up.
        self._cancelled = False
        #: Scans that wait for a blocked site, and when it may be asked again.
        self._not_before: dict[int, float] = {}
        #: Scans whose listings have all been searched once. They only wait for a second look, so
        #: the others come first.
        self._searched: set[int] = set()
        #: Scans that failed and have already got their second try.
        self._tried_again: set[int] = set()
        self._outages: dict[str, Outage] = {}
        self._awake = Awake()
        self._matcher: tuple[object, Matcher] | None = None

        self._closed = False
        self._store.mark_interrupted()
        self._store.purge_expired()
        self._loop = asyncio.new_event_loop()
        self._wake = asyncio.Event()
        #: Set when stored results may need another look.
        self._look_again = asyncio.Event()
        self._thread = threading.Thread(target=self._main, name="scan-engine", daemon=True)
        self._thread.start()

    # ----------------------------------------------------------------- engine thread

    def _main(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        finally:
            self._loop.run_until_complete(self._loop.shutdown_default_executor())
            self._loop.close()

    async def _serve(self) -> None:
        checks = asyncio.create_task(self._check_reviews())
        try:
            await self._serve_queue()
        finally:
            checks.cancel()
            await asyncio.gather(checks, return_exceptions=True)

    async def _check_reviews(self) -> None:
        """Beside the scans: bring stored Review results in line with the present rules."""
        while True:
            self._look_again.clear()
            config = self._config
            try:
                # Any matcher says what its version is without loading a model.
                matcher = await asyncio.to_thread(self._components.matcher, Source.EBAY, config)
                await recheck(
                    self._store,
                    rules_of(matcher.version, config.matching),
                    matcher,
                    self._show,
                    # Without pictures most matches could not be confirmed, right as they may be.
                    doubts=config.matching.image_matching_enabled,
                )
            except Exception:
                log.exception("Checking the Review list failed")
            await self._look_again.wait()

    def _show(self, scan_ids: set[int]) -> None:
        """Let the window know of new matches. A running scan reports its figures by itself."""
        if self._run is None and (progress := self.progress(sorted(scan_ids)[-1:])) is not None:
            self._publish(progress)

    async def _serve_queue(self) -> None:
        while not self._closed:
            if self._queue and not self._held:
                try:
                    await self._run_scan(self._next())
                except Exception:
                    # Nothing else may run into this, and the next store can still be scanned.
                    log.exception("A scan could not be wound up")
                    self._current = None
            else:
                self._wake.clear()
                self._awake.keep(False)
                await self._close_matcher()
                await self._wake.wait()
        await self._close_matcher()

    def _next(self) -> int:
        """The first scan with something to do. If all wait for a site, the first of them.

        Scans that only need a second look come after those that have not been searched yet.
        """
        ready = [i for i in self._queue if self._is_ready(i)]
        scan_id = min(ready, key=self._searched.__contains__, default=self._queue[0])
        self._queue.remove(scan_id)
        self._not_before.pop(scan_id, None)
        self._searched.discard(scan_id)
        return scan_id

    def _is_ready(self, scan_id: int) -> bool:
        return self._not_before.get(scan_id, 0.0) <= time.monotonic()

    def _others_ready(self) -> bool:
        return any(self._is_ready(i) for i in self._queue if i not in self._searched)

    async def _run_scan(self, scan_id: int) -> None:
        self._current = scan_id
        self._stop_state, self._cancelled = ScanState.STOPPED, False
        self._awake.keep(self._config.queue.keep_awake)
        self._set_state(scan_id, Outcome(ScanState.RUNNING))
        ended = asyncio.Event()
        saver = asyncio.create_task(self._save_regularly(ended))
        self._run_task = asyncio.create_task(self._execute(scan_id))
        try:
            outcome = await self._run_task
        except asyncio.CancelledError:
            outcome = Outcome(self._stop_state)
        except (AuthError, NotConfigured) as exc:
            issue = Issue.AUTH if isinstance(exc, AuthError) else Issue.NOT_CONFIGURED
            outcome = Outcome(ScanState.PAUSED, str(exc), issue)
        except ProviderError as exc:
            outcome = Outcome(ScanState.FAILED, str(exc), Issue.UNKNOWN)
        except Exception as exc:
            log.exception("Scan %d failed", scan_id)
            outcome = Outcome(
                ScanState.FAILED, f"The scan failed: {exc or type(exc).__name__}", Issue.UNKNOWN
            )
        finally:
            self._run = self._run_task = self._live = None
            ended.set()
            await saver
        if self._cancelled and outcome.state in (ScanState.PAUSED, ScanState.QUEUED):
            outcome = Outcome(self._stop_state)
        if self._stop_state is ScanState.QUEUED and outcome.state is ScanState.PAUSED:
            outcome = Outcome(ScanState.QUEUED)  # it was about to make way for another one
        if outcome.state is ScanState.PAUSED:
            self._queue.appendleft(scan_id)
            self._held = True
        elif outcome.state is ScanState.QUEUED:
            self._queue.append(scan_id)
            self._not_before[scan_id] = outcome.again_at
            if outcome.searched:
                self._searched.add(scan_id)
        elif self._gets_second_try(scan_id, outcome):
            self._tried_again.add(scan_id)
            self._queue.append(scan_id)
            message = f"{outcome.message.rstrip('. ')}. It is tried again after the other stores."
            outcome = Outcome(ScanState.QUEUED, message)
        await self._save_queue()
        if outcome.state is ScanState.PAUSED and not self._held:
            outcome = Outcome(ScanState.QUEUED)  # another store was chosen meanwhile
        # Stop or Remove may have taken it out of the queue meanwhile. Then its state is set.
        if scan_id in self._queue or outcome.state not in (ScanState.PAUSED, ScanState.QUEUED):
            self._set_state(scan_id, outcome)
        self._current = None
        self._look_again.set()

    def _gets_second_try(self, scan_id: int, outcome: Outcome) -> bool:
        """Whether a failed store is worth another try once the others are done."""
        return (
            outcome.state is ScanState.FAILED
            and outcome.issue is not Issue.INVALID_STORE
            and scan_id not in self._tried_again
            and bool(self._queue)
        )

    async def _save_regularly(self, ended: asyncio.Event) -> None:
        """A long wait or a crash then costs a few minutes of links at most."""
        while not ended.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(ended.wait(), _SAVE_EVERY)
                return
            await self._write_file(final=False)

    async def _save_queue(self) -> None:
        """After each store: bring the CSV up to date, and see whether the queue is done.

        Comes before the store's final state is published, so whoever learns of the end finds
        the report as well.
        """
        if self._cancelled:
            # The user ended it, perhaps after a slip. Only a file that exists is kept current.
            if self._file is not None and self._file.report.path:
                await self._write_file(final=False)
            return
        await self._write_file(final=not self._queue)
        # Another store may have come in meanwhile, or the user has pressed Stop.
        if self._file is not None and not self._queue and not self._cancelled:
            self._file.finish()
            self._tried_again.clear()

    async def _write_file(self, *, final: bool) -> None:
        if self._file is not None:
            try:
                await asyncio.to_thread(self._file.save, self._config, final=final)
            except Exception:
                log.exception("Saving the links of the queue failed")

    async def _execute(self, scan_id: int) -> Outcome:
        scan, config = self._store.scan(scan_id), self._config
        listings = self._components.listing_provider(scan.source, config)
        candidates: list[CandidateProvider] = []
        try:
            candidates = self._components.candidate_providers(scan.source, config)
            matcher = await self._get_matcher(scan.source, config)
        except BaseException:
            await listings.aclose()
            for provider in candidates:
                await provider.aclose()
            raise
        self._run = ScanRun(
            self._store,
            scan_id,
            config,
            listings,
            candidates,
            matcher,
            self._publish_live,
            outages=self._outages,
            others_ready=self._others_ready,
        )
        return await self._run.run()

    async def _get_matcher(self, source: Source, config: AppConfig) -> Matcher:
        """Reuse the matcher between scans: loading its image model takes seconds."""
        key = (source is Source.DEMO, config.matching, config.engine.network_concurrency)
        if self._matcher is not None:
            if self._matcher[0] == key:
                return self._matcher[1]
            await self._close_matcher()
        matcher = await asyncio.to_thread(self._components.matcher, source, config)
        self._matcher = (key, matcher)
        return matcher

    async def _close_matcher(self) -> None:
        if self._matcher is not None:
            old, self._matcher = self._matcher[1], None
            await asyncio.to_thread(old.close)

    def _set_state(self, scan_id: int, outcome: Outcome) -> None:
        self._store.update_scan(
            scan_id, state=outcome.state, message=outcome.message, issue=outcome.issue
        )
        if (progress := self.progress([scan_id])) is not None:
            self._publish(progress)

    def _publish_live(self, progress: ScanProgress) -> None:
        self._live = progress
        self._publish(progress)

    def _publish(self, progress: ScanProgress) -> None:
        with self._callback_lock:
            callbacks = list(self._callbacks)
        for callback in callbacks:
            try:
                callback(progress)
            except Exception:
                log.exception("Progress callback failed")

    def _post(self, work: Callable[[], None]) -> None:
        if not self._closed:
            self._loop.call_soon_threadsafe(work)

    # ----------------------------------------------------------------- commands

    def start(
        self,
        inputs: Sequence[str],
        *,
        demo: bool = False,
        mode: SearchMode = SearchMode.CASCADE,
        full: bool = False,
    ) -> list[int]:
        texts = [text.strip().strip('"') for text in inputs]
        if not texts or not all(texts):
            raise ValueError("Enter an eBay store address or seller name.")
        scan_ids: list[int] = []
        queue_id = next((s.queue_id for s in self._store.scans() if s.state.is_active), None)
        for text in texts:
            is_file = text.lower().endswith(".csv")
            source = Source.DEMO if demo else Source.CSV if is_file else Source.EBAY
            label = Path(text).name if is_file else text
            scan_ids.append(self._store.create_scan(source, text, label, mode, queue_id, full=full))
            queue_id = queue_id or scan_ids[0]

        def work() -> None:
            self._enqueue(scan_ids)
            self._run_first(scan_ids)

        self._post(work)
        return scan_ids

    def _enqueue(self, scan_ids: Sequence[int]) -> None:
        """Add scans to the current queue. If it has ended, theirs becomes the current one."""
        busy = self._current is not None or bool(self._queue)
        if self._file is None or not busy:
            queue_id = max(self._store.scan(i).queue_id for i in scan_ids)
            self._file = QueueFile(self._store, queue_id, self._csv_folder)
        current = self._file.report.queue_id
        for scan_id in scan_ids:
            if self._store.scan(scan_id).queue_id != current:
                self._store.update_scan(scan_id, queue_id=current)
        self._file.refresh()
        self._queue.extend(i for i in scan_ids if i not in self._queue)
        self._wake.set()

    def _run_first(self, chosen: Sequence[int]) -> bool:
        """If a scan is paused that the user has not chosen, run the ``chosen`` ones before it.

        The paused one goes on by itself at the end of the queue, so that nothing is left out of
        a night with several stores.
        """
        if self._held and self._queue[0] not in chosen:
            paused = self._queue.popleft()
            self._queue.append(paused)
            self._set_state(paused, Outcome(ScanState.QUEUED))
            self._held = False
        elif (
            self._run is not None
            and self._run_task is not None
            and self._run.scan_id not in chosen
            and self._store.scan(self._run.scan_id).state is ScanState.PAUSED
        ):
            self._stop_state = ScanState.QUEUED
            self._run_task.cancel()
        else:
            return False
        first = [i for i in self._queue if i in chosen]
        self._queue = deque([*first, *(i for i in self._queue if i not in chosen)])
        return True

    def pause(self) -> None:
        def work() -> None:
            if self._run is not None:
                self._awake.keep(False)
                self._run.pause()
                self._set_state(self._run.scan_id, Outcome(ScanState.PAUSED))

        self._post(work)

    def resume(self, scan_ids: Sequence[int] | None = None) -> None:
        def work() -> None:
            # The user wants no more waiting, whatever a blocked site has said so far.
            self._not_before.clear()
            for outage in self._outages.values():
                outage.suspended = None
            chosen = sorted(set(scan_ids or ()))
            if more := [i for i in chosen if i not in self._queue and i != self._current]:
                self._tried_again.difference_update(more)
                self._enqueue(more)
                for scan_id in more:
                    self._set_state(scan_id, Outcome(ScanState.QUEUED))
            if chosen and self._run_first(chosen):
                return
            if self._run is not None:
                self._awake.keep(self._config.queue.keep_awake)
                self._run.resume()
                self._set_state(self._run.scan_id, Outcome(ScanState.RUNNING))
            self._held = False
            self._wake.set()

        self._post(work)

    def stop(self) -> None:
        self._post(self._cancel)

    def _cancel(self, state: ScanState = ScanState.STOPPED) -> None:
        self._stop_state, self._cancelled = state, True
        self._not_before.clear()
        self._tried_again.clear()
        while self._queue:
            self._set_state(self._queue.popleft(), Outcome(state))
        self._held = False
        if self._run_task is not None:
            self._run_task.cancel()

    def drop(self, scan_id: int) -> None:
        def work() -> None:
            if scan_id not in self._queue or self._held:
                return
            self._queue.remove(scan_id)
            self._not_before.pop(scan_id, None)
            if self._store.counts([scan_id]).discovered:
                self._set_state(scan_id, Outcome(ScanState.STOPPED))
            else:
                self._store.delete_scan(scan_id)
            if self._file is not None:
                self._file.refresh()

        self._post(work)

    def retry_failed(self, scan_id: int) -> int:
        count = self._store.requeue(scan_id) + self._store.counts([scan_id]).second_look
        if count:
            self.resume([scan_id])
        return count

    def approve(self, listing_id: str, asin: str) -> None:
        self._store.decide(listing_id, asin, Decision.APPROVED)

    def reject(self, listing_id: str, asin: str) -> None:
        self._store.decide(listing_id, asin, Decision.REJECTED)

    def assign(self, listing_id: str, link: str) -> None:
        asin = asin_from_url(link) or normalize_asin(link)
        if asin is None:
            raise ValueError("This is not a link to a product on Amazon.de.")
        self._store.assign(listing_id, asin)

    def skip(self, listing_id: str) -> None:
        self._store.skip(listing_id)

    def clear_decision(self, listing_id: str) -> None:
        self._store.clear_decision(listing_id)

    def decide_all(
        self, scan_ids: Sequence[int] | None, decision: Decision, before: float
    ) -> tuple[int, float]:
        return self._store.decide_all(scan_ids, decision, before)

    def undo_all(self, key: float) -> int:
        return self._store.undo_all(key)

    def remove(self, scan_id: int) -> None:
        if self._store.scan(scan_id).state.is_active:
            raise ValueError("Stop the scan before you remove it.")
        self._store.delete_scan(scan_id)

    def apply_config(self, config: AppConfig) -> None:
        self._config = config
        self._post(self._look_again.set)

    # ----------------------------------------------------------------- queries

    def scans(self) -> list[ScanSummary]:
        outdated = self._store.outdated_scans()
        return [
            ScanSummary(
                scan_id=scan.id,
                source=scan.source,
                input_text=scan.input_text,
                label=scan.label,
                demo=scan.demo,
                mode=scan.mode,
                outdated=scan.id in outdated,
                created_at=scan.created_at,
                updated_at=scan.updated_at,
                progress=self._progress_at_rest(scan)
                if not scan.state.is_active
                else self._stored_progress([scan.id], scan.id),
            )
            for scan in self._store.scans()
        ]

    def progress(self, scan_ids: Sequence[int] | None = None) -> ScanProgress | None:
        scans = self._store.scans()
        if scan_ids is None:
            outdated = self._store.outdated_scans()
            scans = [s for s in scans if not s.demo and s.id not in outdated]
        else:
            scans = [s for s in scans if s.id in scan_ids]
        if not scans:
            return None
        # What is going on right now, else what comes next, else the newest.
        active = [s for s in reversed(scans) if s.state.is_active]
        at_work = [s for s in active if s.state is not ScanState.QUEUED]
        lead = (at_work or active or scans)[0]
        progress = self._stored_progress([s.id for s in scans], lead.id)
        live = self._live
        if live is None or live.scan_id != lead.id or lead.state is not ScanState.RUNNING:
            return progress
        return replace(
            progress,
            state=live.state,
            message=live.message,
            issue=live.issue,
            resumes_at=live.resumes_at,
            eta_seconds=live.eta_seconds,
        )

    def _progress_at_rest(self, scan: ScanRecord) -> ScanProgress:
        """Counted once until the scan, a decision or an export changes something."""
        stamp = (scan.updated_at, self._store.edits)
        known = self._at_rest.get(scan.id)
        if known is None or known[0] != stamp:
            known = self._at_rest[scan.id] = stamp, self._stored_progress([scan.id], scan.id)
        return known[1]

    def _stored_progress(self, scan_ids: Sequence[int], lead_id: int) -> ScanProgress:
        scan, counts = self._store.scan(lead_id), self._store.counts(scan_ids)
        return ScanProgress(
            scan_id=scan.id,
            state=scan.state,
            seller=scan.label,
            demo=scan.demo,
            discovered=counts.discovered,
            scanned=counts.scanned,
            matches=counts.links,
            review=counts.review,
            errors=counts.errors,
            unsearched=counts.unsearched,
            unique_links=counts.unique_links,
            discovery_done=scan.discovery_done,
            coverage_complete=scan.coverage_complete,
            message=scan.message,
            issue=scan.issue,
            reused=counts.reused,
            new_links=counts.new_links,
            second_look=counts.second_look,
        )

    def queue_report(self) -> QueueReport | None:
        return self._file.report if self._file is not None else None

    def partitions(self, scan_id: int) -> list[Partition]:
        return self._store.partitions(scan_id)

    def results(self, query: ResultQuery, offset: int = 0, limit: int = 200) -> list[ResultRow]:
        return self._store.results(query, offset, limit)

    def result_count(self, query: ResultQuery) -> int:
        return self._store.result_count(query)

    def detail(self, scan_id: int, listing_id: str) -> ReviewItem | None:
        return self._store.detail(scan_id, listing_id)

    def links(self, scan_ids: Sequence[int] | None = None) -> list[str]:
        return [amazon_url(asin) for asin in self._store.link_asins(scan_ids)]

    def export(
        self,
        path: str | Path,
        fmt: ExportFormat = ExportFormat.CSV,
        header: bool = False,
        scan_ids: Sequence[int] | None = None,
        only_new: bool = False,
    ) -> ExportReport:
        asins = self._store.link_asins(scan_ids, only_new)
        if only_new and not asins:
            raise ValueError("There are no new links since the last export.")
        written = write_links(path, asins, fmt, header)
        self._store.mark_exported(written, scan_ids)
        counts = self._store.counts(scan_ids)
        return ExportReport(
            path=str(path),
            count=len(written),
            exported_before=counts.unique_links - len(written),
            duplicates=counts.links - counts.unique_links,
            pending_review=counts.review,
        )

    def usage(self) -> list[Usage]:
        today = self._store.usage_today()
        live = {u.provider: u for u in self._run.live_usage()} if self._run else {}
        self._last_usage.update(live)
        return [
            replace(self._last_usage.get(name, Usage(name)), requests=u.requests, tokens=u.tokens)
            for name, u in sorted(today.items())
        ]

    def provider_status(self) -> list[ProviderStatus]:
        return self._components.provider_status(self._config)

    # ----------------------------------------------------------------- events

    def subscribe(self, callback: ProgressCallback) -> Callable[[], None]:
        with self._callback_lock:
            self._callbacks.append(callback)

        def unsubscribe() -> None:
            with self._callback_lock:
                if callback in self._callbacks:
                    self._callbacks.remove(callback)

        return unsubscribe

    def shutdown(self, timeout: float = 5.0) -> None:
        if self._closed:
            return
        done: Future[None] = Future()

        def work() -> None:
            self._closed = True
            self._cancel(ScanState.INTERRUPTED)
            self._wake.set()
            done.set_result(None)

        self._loop.call_soon_threadsafe(work)
        done.result(timeout)
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.warning("The engine did not stop within %.0f s", timeout)
        else:
            self._store.close()
