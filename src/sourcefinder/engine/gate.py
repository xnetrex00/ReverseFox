"""One gate per provider: pausing, retry, backoff, blocks, the user's limit, usage records."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NoReturn

from ..interfaces import (
    AuthError,
    Blocked,
    CandidateProvider,
    InvalidResponse,
    ListingProvider,
    NotConfigured,
    Offline,
    PageFailed,
    ProviderUnavailable,
    QuotaExceeded,
    RateLimited,
)
from ..models import Issue, Usage

log = logging.getLogger(__name__)

#: Callers sit out waits up to this long. For longer ones they are sent away.
_SHORT_WAIT = 120.0
#: Shorter waits are normal pacing and not worth telling the user about.
_VISIBLE_WAIT = 5.0
#: A scan does not wait longer than this for a quota to return.
_LONGEST_PAUSE = 86_400.0
_MAX_BACKOFF = 60.0
#: After this many failures in a row, roughly ten minutes, the line counts as down.
_MAX_FAILURES = 15
_OUTAGE_PAUSE = 600.0
#: How often to look whether the connection to the internet is back, and how many times. After that
#: the pauses grow as with any other failure: perhaps only this site cannot be found.
_OFFLINE_PAUSE, _OFFLINE_LOOKS = 10.0, 90
#: Repeated blocks double the pause up to this: one page per hour is no burden for a site.
_LONGEST_BLOCK = 3600.0
#: A browser may not start while the last one is still closing or an update is being installed.
_START_PAUSES = (10.0, 60.0, 300.0)
#: If it has worked before, it is tried again this often. Nobody may be there to help.
_RESTART_PAUSE = 1200.0
#: A request that fails this often is put back, even if nothing else shows that the line works.
_MOST_ATTEMPTS = 6
#: An answer that cannot be read is hardly better at the third try.
_READ_ATTEMPTS = 2
#: Requests in a row without a readable answer that count as trouble of the site.
_MAX_UNREADABLE = 5


class Suspend(Exception):
    """The provider is out of service.

    ``until`` says when it is worth another try (``time.monotonic``); None means not before the
    user has done something.
    """

    def __init__(
        self,
        issue: Issue,
        message: str,
        until: float | None,
        answered: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        """``answered`` tells whether the user has dealt with a site's question."""
        super().__init__(message)
        self.issue = issue
        self.until = until
        self.answered = answered

    def copy(self) -> Suspend:
        """Raising one object thousands of times would grow its traceback each time."""
        return Suspend(self.issue, str(self), self.until, self.answered)


@dataclass(slots=True)
class Outage:
    """What must outlive a scan: the next store may not ask a blocked site any sooner."""

    #: Blocks since the last answer. Each one doubles the pause.
    blocks: int = 0
    suspended: Suspend | None = None


@dataclass(frozen=True, slots=True)
class Trouble:
    issue: Issue
    message: str
    resumes_at: datetime | None


@dataclass(slots=True)
class _Hold:
    until: float = 0.0
    since: float = 0.0
    issue: Issue = Issue.UNKNOWN
    message: str = ""


class ProviderGate[P: ListingProvider | CandidateProvider]:
    """All calls to one provider go through ``call``.

    Trouble holds back every caller of the provider together, so 48 listings do not each find
    out on their own that the connection is gone or that the site shows a CAPTCHA.
    """

    def __init__(
        self,
        provider: P,
        running: asyncio.Event,
        *,
        max_attempts: int,
        requests_left: int | None = None,
        outage: Outage | None = None,
    ) -> None:
        """``requests_left`` is what remains of the user's own limit for this scan.

        ``outage`` is shared by all gates to the same provider, one after another.
        """
        self.provider = provider
        self._running = running
        self._slots = asyncio.Semaphore(max(1, provider.concurrency))
        self._max_attempts = max_attempts
        self._requests_left = requests_left
        self._hold = _Hold()
        self._outage = outage or Outage()
        self._suspended = self._outage.suspended
        self._failures = 0
        self._unreadable = 0
        self._offline = 0
        self._failed_starts = 0
        self._last_success = 0.0
        self._recorded = Usage(provider.name)

    @property
    def name(self) -> str:
        return self.provider.name

    @property
    def suspended(self) -> Suspend | None:
        """Set while the provider is out of service."""
        s = self._suspended
        if s is not None and s.until is not None and s.until <= time.monotonic():
            self._suspended = None
        return self._suspended

    @property
    def suspended_for_now(self) -> bool:
        """Out of service, but coming back by itself."""
        return (s := self.suspended) is not None and s.until is not None

    @property
    def last_success(self) -> float:
        """When the provider answered last (``time.monotonic``), 0 if it never did."""
        return self._last_success

    @property
    def blocks(self) -> int:
        """How often in a row the site has refused access, also in earlier scans."""
        return self._outage.blocks

    # ------------------------------------------------------------- calls

    async def call[T](self, request: Callable[[], Awaitable[T]], timeout: float | None = None) -> T:
        """Run ``request`` until it succeeds or fails for good.

        Raises ``Suspend`` when the provider is out of service, and the provider's own error
        when only this request is at fault. A request that hangs counts as unavailable.
        """
        attempts = failures = unreadable = 0
        #: When this request failed for the last time.
        failed: float | None = None
        while True:
            await self.ready()
            async with self._slots:
                if self._changed():
                    continue
                started = time.monotonic()
                try:
                    async with asyncio.timeout(timeout):
                        result = await request()
                except RateLimited as exc:
                    self._wait(exc.retry_after, Issue.RATE_LIMITED, str(exc))
                except QuotaExceeded as exc:
                    if exc.resets_at is None:
                        self._suspend(Issue.QUOTA, str(exc))
                    seconds = (exc.resets_at - datetime.now(UTC)).total_seconds()
                    self._wait(max(1.0, seconds), Issue.QUOTA, str(exc))
                except Blocked as exc:
                    if (known := self.suspended) is not None:
                        raise known.copy() from exc  # the same block, met by a parallel call
                    pause = min(_LONGEST_BLOCK, exc.retry_after * 2**self._outage.blocks)
                    self._outage.blocks += 1
                    issue = Issue.BLOCKED if exc.asks else Issue.RATE_LIMITED
                    self._suspend(issue, str(exc), pause, exc.answered)
                except Offline as exc:
                    self._no_connection(started, str(exc))
                except (ProviderUnavailable, TimeoutError) as exc:
                    # If the site answers or others got through meanwhile, the request may be the
                    # problem, not the line.
                    others = self._last_success > (started if failed is None else failed)
                    failed = time.monotonic()
                    attempts += others or isinstance(exc, PageFailed)
                    failures += 1
                    if attempts >= self._max_attempts or failures >= _MOST_ATTEMPTS:
                        if isinstance(exc, ProviderUnavailable):
                            raise
                        raise ProviderUnavailable(f"{self.name} did not answer") from exc
                    self._back_off(started, str(exc) or f"{self.name} did not answer")
                except InvalidResponse as exc:
                    unreadable += 1
                    if unreadable >= _READ_ATTEMPTS:
                        self._cannot_read(str(exc))
                        raise
                    await asyncio.sleep(1.0)
                except AuthError as exc:
                    self._suspend(Issue.AUTH, str(exc))
                except NotConfigured as exc:
                    self._start_again(started, str(exc))
                else:
                    self.succeeded()
                    return result

    async def ready(self) -> None:
        """Wait while the scan is paused or the provider needs a moment."""
        while True:
            await self._running.wait()
            if (suspended := self.suspended) is not None:
                raise suspended.copy()
            if self._limit_reached():
                self._suspend(Issue.QUOTA, "Your own search limit for this scan is reached.")
            wait = self._hold.until - time.monotonic()
            if wait <= 0:
                return
            await asyncio.sleep(min(wait, 1.0))

    def succeeded(self) -> None:
        self._last_success = time.monotonic()
        self._failures = self._unreadable = self._offline = self._failed_starts = 0
        self._outage.blocks = 0

    def retry_now(self) -> None:
        """The user wants no more waiting."""
        self._hold = _Hold()
        if self._suspended is not None and self._suspended.until is not None:
            self._suspended = self._outage.suspended = None

    async def notice_answer(self) -> bool:
        """Go on as soon as the user has answered the site's question. Returns whether they have."""
        suspended = self.suspended
        if suspended is None or suspended.answered is None or suspended.until is None:
            return False
        try:
            answered = await suspended.answered()
        except Exception:
            log.exception("Looking at the question of %s failed", self.name)
            return False
        if not answered or self._suspended is not suspended:
            return False
        log.info("The question of %s has been answered", self.name)
        self.retry_now()
        return True

    # ------------------------------------------------------------- trouble

    def _changed(self) -> bool:
        """Whether something happened while the caller waited for a slot."""
        return (
            not self._running.is_set()
            or self.suspended is not None
            or self._hold.until > time.monotonic()
            or self._limit_reached()
        )

    def _limit_reached(self) -> bool:
        left = self._requests_left
        return left is not None and self.provider.usage().requests >= left

    def _suspend(
        self,
        issue: Issue,
        message: str,
        seconds: float | None = None,
        answered: Callable[[], Awaitable[bool]] | None = None,
    ) -> NoReturn:
        until = None if seconds is None else time.monotonic() + seconds
        log.warning("%s is out of service (%s): %s", self.name, issue, message)
        self._suspended = Suspend(issue, message, until, answered)
        if until is not None:
            self._outage.suspended = self._suspended
        raise self._suspended.copy()

    def _wait(self, seconds: float, issue: Issue, message: str) -> None:
        if seconds > _LONGEST_PAUSE:
            self._suspend(issue, message)
        if seconds > _SHORT_WAIT:
            self._suspend(issue, message, seconds)
        now = time.monotonic()
        if now + seconds > self._hold.until:
            self._hold = _Hold(now + seconds, now, issue, message)

    def _back_off(self, started: float, message: str) -> None:
        # Parallel requests that fail together count as one failure.
        if started >= self._hold.since:
            self._failures += 1
            log.warning("%s unavailable (%d in a row): %s", self.name, self._failures, message)
        if self._failures >= _MAX_FAILURES:
            self._failures = 0
            self._suspend(Issue.OFFLINE, message, _OUTAGE_PAUSE)
        seconds = min(_MAX_BACKOFF, 2.0 ** min(self._failures, 6)) * random.uniform(0.8, 1.0)
        self._wait(seconds, Issue.OFFLINE, message)

    def _no_connection(self, started: float, message: str) -> None:
        if started >= self._hold.since:
            self._offline += 1
        if self._offline > _OFFLINE_LOOKS:
            self._back_off(started, message)
        else:
            self._wait(_OFFLINE_PAUSE, Issue.OFFLINE, message)

    def _cannot_read(self, message: str) -> None:
        """One page may be odd. Several in a row mean that the site sends something else now."""
        self._unreadable += 1
        if self._unreadable >= _MAX_UNREADABLE:
            self._unreadable = 0
            pause = min(_LONGEST_BLOCK, _OUTAGE_PAUSE * 2**self._outage.blocks)
            self._outage.blocks += 1
            self._suspend(Issue.UNKNOWN, message, pause)

    def _start_again(self, started: float, message: str) -> None:
        if started < self._hold.since:
            return  # a parallel request has already reported it
        if self._failed_starts >= len(_START_PAUSES):
            if self._last_success:
                self._suspend(Issue.NOT_CONFIGURED, message, _RESTART_PAUSE)
            self._suspend(Issue.NOT_CONFIGURED, message)
        log.warning("%s could not start: %s", self.name, message)
        self._failed_starts += 1
        self._wait(_START_PAUSES[self._failed_starts - 1], Issue.NOT_CONFIGURED, message)

    # ------------------------------------------------------------- status

    def trouble(self) -> Trouble | None:
        """Why the provider is out of reach at the moment, if it is worth showing."""
        now = time.monotonic()
        if (suspended := self.suspended) is not None:
            until = suspended.until
            resumes = None if until is None else _clock(until - now)
            return Trouble(suspended.issue, str(suspended), resumes)
        hold = self._hold
        if hold.until > now and hold.until - hold.since >= _VISIBLE_WAIT:
            return Trouble(hold.issue, hold.message, _clock(hold.until - now))
        return None

    def unrecorded_usage(self) -> tuple[int, int]:
        """Requests and tokens since the last call of this method."""
        now, before = self.provider.usage(), self._recorded
        self._recorded = now
        return now.requests - before.requests, now.tokens - before.tokens


def _clock(seconds: float) -> datetime:
    return datetime.now(UTC) + timedelta(seconds=seconds)
