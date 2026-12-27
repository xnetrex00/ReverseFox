"""Stored Review results are judged again when the rules have changed."""

import time

from fakes import FakeMatcher, FakeStore, Rig, asin, make_listing

from sourcefinder.config import AppConfig
from sourcefinder.db.reuse import rules_of
from sourcefinder.db.store import FinishedListing, Store
from sourcefinder.engine.recheck import recheck
from sourcefinder.models import (
    Candidate,
    Decision,
    MatchResult,
    MatchStatus,
    Partition,
    PartitionStatus,
    ResultQuery,
    ResultView,
    ScanState,
    Source,
)

RULES = "new rules"


class Judge(FakeMatcher):
    """Exact, open or nothing, as the Amazon title says. A title "offline" has no picture."""

    version = "new"

    async def prepare(self, listing, candidates):
        return {"picture": None if candidates[0].title == "offline" else object()}

    def match_batch(self, jobs):
        self.batches.append(len(jobs))
        return [
            MatchResult(j.listing.listing_id, MatchStatus(c.title), 95.0, c)
            for j in jobs
            for c in j.candidates[:1]
        ]


def shop_with_reviews(store: Store, titles: list[str], version="old rules|text") -> int:
    scan = store.create_scan(Source.EBAY, "shop", "shop")
    listings = [make_listing(n) for n in range(len(titles))]
    store.save_page(scan, listings, Partition("all", PartitionStatus.COMPLETE))
    finished = [
        FinishedListing(
            row=item.row,
            listing_id=item.listing.listing_id,
            fingerprint=item.fingerprint,
            result=MatchResult(
                item.listing.listing_id, MatchStatus.REVIEW, 80.0, Candidate(asin(n), title)
            ),
        )
        for n, (item, title) in enumerate(zip(store.pending(scan, 0, 99), titles, strict=True))
    ]
    store.save_results(scan, finished, version)
    store.update_scan(scan, state=ScanState.COMPLETED, discovery_done=True)
    return scan


def rows(store: Store, view: ResultView) -> list[str | None]:
    return [r.asin for r in store.results(ResultQuery(None, view), 0, 99)]


async def test_clear_cases_become_links_and_the_rest_stays(store: Store):
    scan = shop_with_reviews(store, ["exact", "review", "not_found", "exact"])
    changed: list[set[int]] = []
    assert await recheck(store, RULES, Judge(), changed.append) == (4, 2)
    assert rows(store, ResultView.LINKS) == [asin(0), asin(3)]
    assert rows(store, ResultView.REVIEW) == [asin(1), asin(2)]
    assert changed == [{scan}]
    # Everything has been judged by these rules now.
    again = Judge()
    assert await recheck(store, RULES, again, changed.append) == (0, 0)
    assert again.batches == []


async def test_what_the_user_has_decided_is_left_alone(store: Store):
    shop_with_reviews(store, ["exact", "exact", "exact"])
    store.skip(make_listing(0).listing_id)
    store.decide(make_listing(1).listing_id, asin(1), Decision.REJECTED)
    assert await recheck(store, RULES, Judge(), lambda _: None) == (1, 1)
    assert rows(store, ResultView.LINKS) == [asin(2)]


async def test_a_choice_made_meanwhile_wins(store: Store):
    shop_with_reviews(store, ["exact"])
    (old,) = store.reviews_of_other_rules(RULES, 0, 9)
    store.skip(old.listing_id)
    new = MatchResult(old.listing_id, MatchStatus.EXACT, 99.0, old.result.candidate)
    assert store.save_rechecked(RULES, [(old, new)]) == set()
    assert rows(store, ResultView.LINKS) == []


async def test_without_a_connection_it_is_tried_again_later(store: Store):
    shop_with_reviews(store, ["offline"] * 9 + ["exact"])
    judge = Judge()
    assert await recheck(store, RULES, judge, lambda _: None) == (0, 0)
    assert judge.batches == []
    assert len(store.reviews_of_other_rules(RULES, 0, 99)) == 10


def test_runs_by_itself_when_the_app_starts(store: Store):
    scan = shop_with_reviews(store, ["exact", "review"])
    started = time.time()
    rig = Rig(store, FakeStore([]), None, Judge())
    try:
        assert rig.wait(lambda p: p.scan_id == scan and p.matches == 1).review == 1
        assert rig.shop.calls == []  # no page was read
        assert time.time() - started < 5
    finally:
        rig.controller.shutdown()


def test_a_scan_notes_the_same_rules(store: Store):
    """Otherwise every start of the app would judge everything again."""
    rig = Rig(store, FakeStore([make_listing(1)]), None, Judge())
    try:
        rig.scan()
        (version,) = store._read.execute("SELECT matcher_version FROM matches").fetchone()
        assert version.startswith(f"{rules_of('new', AppConfig().matching)}|")
    finally:
        rig.controller.shutdown()
