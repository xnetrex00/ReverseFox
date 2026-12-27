"""Judges stored Review results again when the rules for a match have changed.

This needs no search: the products found are in the database. Only their pictures are downloaded,
from the picture servers. No page of eBay, Amazon or Google is loaded.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

from ..db.store import Store, StoredReview
from ..interfaces import Matcher
from ..models import MatchJob, MatchStatus

log = logging.getLogger(__name__)

#: Small, so that the app can close quickly and a running scan gets its turn.
_BATCH = 8


async def recheck(
    store: Store,
    rules: str,
    matcher: Matcher,
    changed: Callable[[set[int]], None],
) -> tuple[int, int]:
    """Go through the results that are open for review and were judged by other rules.

    Clear cases become exact matches. The others stay, with the reasons of the new rules, and are
    not looked at again. ``changed`` gets the scans with new exact matches after each step.
    Returns how many results were judged and how many of them are exact now.
    """
    loop, last = asyncio.get_running_loop(), 0
    thread = ThreadPoolExecutor(1, "recheck")
    judged = exact = 0
    try:
        while items := await loop.run_in_executor(
            thread, store.reviews_of_other_rules, rules, last, _BATCH
        ):
            last = items[-1].row
            jobs = await asyncio.gather(*(_prepare(matcher, item) for item in items))
            ready = [(i, job) for i, job in zip(items, jobs, strict=True) if job is not None]
            if not ready and len(items) == _BATCH:
                log.info("Review check stopped: no picture can be loaded")
                break
            results = await loop.run_in_executor(thread, matcher.match_batch, [j for _, j in ready])
            save = partial(store.save_rechecked, rules)
            new = await loop.run_in_executor(
                thread, save, [(i, r) for (i, _), r in zip(ready, results, strict=True)]
            )
            judged += len(ready)
            exact += sum(r.status is MatchStatus.EXACT for r in results)
            if new:
                changed(new)
    finally:
        await asyncio.to_thread(thread.shutdown)
        await asyncio.to_thread(matcher.close)
        if (aclose := getattr(matcher, "aclose", None)) is not None:
            await aclose()
    if judged:
        log.info("Review check: %d results judged again, %d are exact now", judged, exact)
    return judged, exact


async def _prepare(matcher: Matcher, item: StoredReview) -> MatchJob | None:
    """None if no picture could be loaded, for example without a connection."""
    result = item.result
    found = tuple(c for c in (result.candidate, *result.alternatives) if c is not None)
    prepared = await matcher.prepare(item.listing, found)
    return None if _nothing_loaded(prepared) else MatchJob(item.listing, found, prepared)


def _nothing_loaded(prepared: Any) -> bool:
    return isinstance(prepared, Mapping) and bool(prepared) and not any(prepared.values())

