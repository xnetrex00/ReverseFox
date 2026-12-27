"""One gate per provider: pausing, retry, backoff, user limits and usage records."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from ..interfaces import (
    AuthError,
    CandidateProvider,
    InvalidResponse,
    ListingProvider,
    NotConfigured,
    ProviderUnavailable,
    QuotaExceeded,
    RateLimited,
)
from ..models import Issue, Usage

log = logging.getLogger(__name__)

#: Shorter waits are normal pacing and not worth telling the user about.
_VISIBLE_WAIT = 5.0
_MAX_BACKOFF = 60.0


class Suspend(Exception):
    """The scan cannot continue until the user does something."""

    def __init__(self, issue: Issue, message: str) -> None:
        super().__init__(message)
        self.issue = issue


@dataclass(frozen=True, slots=True)
class Limit:
    """The user's own cap on a provider."""

    #: "requests" or "tokens"
    unit: str
    #: "day" or "scan"
    per: str
    value: int
    #: Consumption before this run, on the same day or in the same scan.
    used_before: int = 0


@dataclass(slots=True)
class _Hold:
    until: float = 0.0
    since: float = 0.0
    issue: Issue = Issue.UNKNOWN
    message: str = ""


class ProviderGate[P: ListingProvider | CandidateProvider]:
    """All calls to one provider go through ``call``.

    Rate limits and outages hold back every caller of the provider together, so 48 listings do
    not each find out on their own that the connection is gone.
    """

    def __init__(
        self,
        provider: P,
        running: asyncio.Event,
        *,
        concurrency: int,
        max_attempts: int,
        limit: Limit | None = None,
    ) -> None:
        self.provider = provider
        self._running = running
        self._slots = asyncio.Semaphore(max(1, concurrency))
        self._max_attempts = max_attempts
        self._limit = limit
        self._limit_day = date.today()
        self._used_before = limit.used_before if limit else 0
        self._hold = _Hold()
        self._failures = 0
        self._last_success = 0.0
        self._recorded = Usage(provider.name)

    # ------------------------------------------------------------- calls

    async def call[T](self, request: Callable[[], Awaitable[T]]) -> T:
        """Run ``request`` until it succeeds, fails for good, or the scan has to stop.

        Raises ``Suspend`` when the user has to act, and the provider's own error when only
        this request is at fault.
        """
        attempts = 0
        while True:
            await self.ready()
            async with self._slots:
                if self._blocked():
                    continue
                started = time.monotonic()
                try:
                    result = await request()
                except RateLimited as exc:
                    self._block(exc.retry_after, Issue.RATE_LIMITED, str(exc))
                except QuotaExceeded as exc:
                    if exc.resets_at is None:
                        raise Suspend(Issue.QUOTA, str(exc)) from exc
                    wait = (exc.resets_at - datetime.now(UTC)).total_seconds()
                    self._block(max(wait, 1.0), Issue.QUOTA, str(exc))
                except ProviderUnavailable as exc:
                    # If others got through meanwhile, the request is the problem, not the line.
                    if self._last_success > started:
                        attempts += 1
                        if attempts >= self._max_attempts:
                            raise
                    self._back_off(started, exc)
                except InvalidResponse:
                    attempts += 1
                    if attempts >= self._max_attempts:
                        raise
                    self._block(1.0, Issue.UNKNOWN, "")
                except AuthError as exc:
                    raise Suspend(Issue.AUTH, str(exc)) from exc
                except NotConfigured as exc:
                    raise Suspend(Issue.NOT_CONFIGURED, str(exc)) from exc
                else:
                    self.succeeded()
                    return result

    async def ready(self) -> None:
        """Wait while the scan is paused or the provider is held back; check the limit."""
        while True:
            await self._running.wait()
            wait = self._hold.until - time.monotonic()
            if wait > 0:
                await asyncio.sleep(min(wait, 1.0))
            elif self._limit_reached():
                self._enforce_limit()
            else:
                return

    def succeeded(self) -> None:
        self._last_success = time.monotonic()
        self._failures = 0

    def _blocked(self) -> bool:
        return not self._running.is_set() or self._hold.until > time.monotonic()

    def _block(self, seconds: float, issue: Issue, message: str) -> None:
        now = time.monotonic()
        if now + seconds > self._hold.until:
            self._hold = _Hold(now + seconds, now, issue, message)

    def _back_off(self, started: float, exc: ProviderUnavailable) -> None:
        # Parallel requests that fail together count as one failure.
        if started >= self._hold.since:
            self._failures += 1
            log.warning("%s unavailable (%d in a row): %s", self.name, self._failures, exc)
        wait = min(_MAX_BACKOFF, 2.0 ** min(self._failures, 6)) * random.uniform(0.8, 1.0)
        self._block(wait, Issue.OFFLINE, f"{self.name} cannot be reached: {exc}")

    # ------------------------------------------------------------- limits and usage

    @property
    def name(self) -> str:
        return self.provider.name

    def _limit_reached(self) -> bool:
        limit = self._limit
        if limit is None or limit.value <= 0:
            return False
        used: int = getattr(self.provider.usage(), limit.unit)
        if limit.per == "day" and date.today() != self._limit_day:
            self._limit_day = date.today()
            self._used_before = -used
        return self._used_before + used >= limit.value

    def _enforce_limit(self) -> None:
        limit = self._limit
        assert limit is not None
        what = f"Your limit of {limit.value:,} {self.name} {limit.unit}"
        if limit.per == "scan":
            raise Suspend(
                Issue.QUOTA,
                f"{what} for one scan is used up. Raise it in Settings, then press Resume.",
            )
        now = datetime.now()
        midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
        self._block(
            (midnight - now).total_seconds() + 1, Issue.QUOTA, f"{what} for today is used up."
        )

    def unrecorded_usage(self) -> tuple[int, int]:
        """Requests and tokens since the last call of this method."""
        now, before = self.provider.usage(), self._recorded
        self._recorded = now
        return now.requests - before.requests, now.tokens - before.tokens

    # ------------------------------------------------------------- status

    def waiting(self) -> tuple[Issue, str] | None:
        """Why the provider is held back, if it is worth showing."""
        hold = self._hold
        left = hold.until - time.monotonic()
        if left <= 0 or hold.until - hold.since < _VISIBLE_WAIT:
            return None
        return hold.issue, f"{hold.message} Continuing in {_duration(left)}."

    def seconds_needed(self, listings: int, finished: int) -> float | None:
        """Time that ``listings`` more listings take at the provider's own pace, if limited."""
        usage = self.provider.usage()
        if not finished or not usage.refill_per_minute or usage.tokens_left is None:
            return None
        missing = listings * usage.tokens / finished - usage.tokens_left
        return max(0.0, missing) / usage.refill_per_minute * 60


def _duration(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    until = datetime.now().astimezone() + timedelta(seconds=seconds)
    return f"{seconds / 3600:.0f} h (at {until:%H:%M})"
