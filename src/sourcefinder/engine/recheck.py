"""Judges stored results again when the rules for a match have changed.

This needs no search: the products found are in the database. Only their pictures are downloaded,
from the picture servers. No page of eBay, Amazon or Google is loaded.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from typing import Any

from ..db.store import Store, StoredReview
from ..interfaces import Matcher
from ..models import MatchJob, MatchResult, MatchStatus, Verdict

log = logging.getLogger(__name__)

#: Small, so that the app can close quickly and a running scan gets its turn.
_BATCH = 8

_Load = Callable[[str, int, int], list[StoredReview]]
_Settle = Callable[[StoredReview, MatchJob, MatchResult], MatchResult]


async def recheck(
    store: Store,
    rules: str,
    matcher: Matcher,
    changed: Callable[[set[int]], None],
    *,
    doubts: bool = False,
) -> tuple[int, int]:
    """Go through the results that are open for review and were judged by other rules.

    Clear cases become exact matches. The others stay, with the reasons of the new rules, and are
    not looked at again. With ``doubts``, exact matches that the new rules no longer confirm are
    then put up for review. ``changed`` gets the scans with other links after each step.
    Returns how many results were open and how many of them are exact now.
    """
    loop = asyncio.get_running_loop()
    thread = ThreadPoolExecutor(1, "recheck")

    async def go_through(load: _Load, settle: _Settle, wanted: MatchStatus) -> tuple[int, int]:
        last = judged = found = 0
        while items := await loop.run_in_executor(thread, load, rules, last, _BATCH):
            last = items[-1].row
            jobs = await asyncio.gather(*(_prepare(matcher, item) for item in items))
            ready = [(i, job) for i, job in zip(items, jobs, strict=True) if job is not None]
            if not ready and len(items) == _BATCH:
                log.info("Checking stored results stopped: no picture can be loaded")
                break
            results = await loop.run_in_executor(thread, matcher.match_batch, [j for _, j in ready])
            settled = [
                (item, settle(item, job, new))
                for (item, job), new in zip(ready, results, strict=True)
            ]
            scans = await loop.run_in_executor(
                thread, partial(store.save_rechecked, rules), settled
            )
            judged += len(ready)
            found += sum(new.status is wanted for _, new in settled)
            if scans:
                changed(scans)
        return judged, found

    try:
        judged, exact = await go_through(
            store.reviews_of_other_rules, lambda _old, _job, new: new, MatchStatus.EXACT
        )
        if judged:
            log.info("Review check: %d results judged again, %d are exact now", judged, exact)
        if doubts:
            seen, doubtful = await go_through(
                store.matches_of_other_rules, _confirmed, MatchStatus.REVIEW
            )
            if seen:
                log.info("Match check: %d judged again, %d need a review now", seen, doubtful)
    finally:
        await asyncio.to_thread(thread.shutdown)
        await asyncio.to_thread(matcher.close)
        if (aclose := getattr(matcher, "aclose", None)) is not None:
            await aclose()
    return judged, exact


def _confirmed(old: StoredReview, job: MatchJob, new: MatchResult) -> MatchResult:
    """An exact match stays one unless the new rules have seen what the old ones saw."""
    was = old.result.candidate
    if was is None or new.status is MatchStatus.ERROR:
        return old.result
    if new.status is MatchStatus.EXACT and new.candidate and new.candidate.asin == was.asin:
        return new
    # That a search for the EAN found it is not stored in a way that could be judged again.
    if any(e.name == "GTIN" and e.verdict is Verdict.SUPPORT for e in old.result.evidence):
        return old.result
    pictures = job.prepared if isinstance(job.prepared, Mapping) else {}
    first = (*job.listing.image_urls[:1], *was.image_urls[:1])
    if any(url in pictures and pictures[url] is None for url in first):
        return old.result
    if new.status is MatchStatus.REVIEW and new.candidate is not None:
        return new
    found = (new.candidate, *new.alternatives) if new.candidate else new.alternatives
    others = tuple(c for c in found if c.asin != was.asin)
    return replace(new, status=MatchStatus.REVIEW, candidate=was, alternatives=others)


async def _prepare(matcher: Matcher, item: StoredReview) -> MatchJob | None:
    """None if no picture could be loaded, for example without a connection."""
    result = item.result
    found = tuple(c for c in (result.candidate, *result.alternatives) if c is not None)
    prepared = await matcher.prepare(item.listing, found)
    return None if _nothing_loaded(prepared) else MatchJob(item.listing, found, prepared)


def _nothing_loaded(prepared: Any) -> bool:
    return isinstance(prepared, Mapping) and bool(prepared) and not any(prepared.values())
