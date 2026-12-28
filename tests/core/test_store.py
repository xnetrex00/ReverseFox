import sqlite3
import subprocess
import sys
import textwrap
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from sourcefinder.db import Store
from sourcefinder.db.store import FinishedListing
from sourcefinder.models import (
    VERSIONS,
    Candidate,
    Decision,
    Evidence,
    Listing,
    MatchResult,
    MatchStatus,
    Partition,
    PartitionStatus,
    ResultQuery,
    ResultView,
    ScanState,
    Source,
    Verdict,
)

A, B, C, D = "B08N5WRWNW", "B07PGL2ZSL", "B09B8V1LZ3", "B0BDJ7RQ2X"
PAGE = Partition("all")


def listing(number: int, title: str | None = None) -> Listing:
    return Listing(
        f"v1|{number}|0",
        "shop",
        title or f"Produkt {number}",
        url=f"https://www.ebay.de/itm/{number}",
        image_urls=(f"https://i.ebayimg.com/{number}.jpg",),
        attributes={"Farbe": "Rot"},
    )


def match(
    number: int, asin: str | None, status: MatchStatus = MatchStatus.EXACT, *others: str
) -> MatchResult:
    return MatchResult(
        f"v1|{number}|0",
        status,
        95.0,
        Candidate(asin, f"Amazon {asin}") if asin else None,
        (Evidence("Title", 0.9, Verdict.SUPPORT, "similar"),),
        tuple(Candidate(o, f"Amazon {o}") for o in others),
        error="boom" if status is MatchStatus.ERROR else None,
    )


def new_scan(store: Store, *listings: Listing, source: Source = Source.EBAY) -> int:
    scan_id = store.create_scan(source, "shop", "shop")
    store.save_page(scan_id, listings, PAGE)
    return scan_id


def finish(store: Store, scan_id: int, *results: MatchResult) -> None:
    rows = {p.listing.listing_id: p for p in store.pending(scan_id, 0, 1000)}
    store.save_results(
        scan_id,
        [
            FinishedListing(rows[r.listing_id].row, r.listing_id, rows[r.listing_id].fingerprint, r)
            for r in results
        ],
        "v1",
    )


def test_listings_survive_a_round_trip(store: Store) -> None:
    scan_id = new_scan(store, listing(1))
    assert [p.listing for p in store.pending(scan_id, 0, 10)] == [listing(1)]


def test_a_connection_ends_with_its_thread(store: Store) -> None:
    """Every scan has threads of its own, and the app may stay open for many scans."""
    store.known_products("x", ["a"], 0.0)
    for _ in range(3):
        with ThreadPoolExecutor(1) as thread:
            thread.submit(store.known_products, "x", ["a"], 0.0).result()
    assert len(store._readers) == 1


def test_repeated_listings_are_stored_once(store: Store) -> None:
    scan_id = new_scan(store, listing(1), listing(2), listing(1))
    assert store.save_page(scan_id, [listing(2), listing(3)], PAGE) == 1
    assert store.counts([scan_id]).discovered == 3


def test_partitions_keep_their_position(store: Store) -> None:
    scan_id = new_scan(store)
    half = Partition("cat:1", expected=400, retrieved=200, cursor="200", parent="all")
    store.save_page(scan_id, [], half)
    assert store.partitions(scan_id) == [PAGE, half]
    done = Partition("cat:1", PartitionStatus.COMPLETE, expected=400, retrieved=400)
    store.save_page(scan_id, [], done)
    assert store.partitions(scan_id) == [PAGE, done]


def test_page_and_partition_are_stored_together(store: Store) -> None:
    scan_id = new_scan(store)

    def broken_page():
        yield listing(1)
        raise RuntimeError("crash in the middle")

    with pytest.raises(RuntimeError):
        store.save_page(scan_id, broken_page(), Partition("p", PartitionStatus.COMPLETE))
    assert store.counts([scan_id]).discovered == 0
    assert store.partitions(scan_id) == [PAGE]


def test_finished_listings_leave_the_queue(store: Store) -> None:
    scan_id = new_scan(store, listing(1), listing(2))
    finish(store, scan_id, match(1, A))
    assert [p.listing.listing_id for p in store.pending(scan_id, 0, 10)] == ["v1|2|0"]


def test_one_link_per_asin_within_and_across_stores(store: Store) -> None:
    first = new_scan(store, listing(1), listing(2), listing(3))
    finish(store, first, match(1, A), match(2, A.lower()), match(3, B))
    second = new_scan(store, listing(4), listing(5))
    finish(store, second, match(4, B), match(5, C))
    assert store.link_asins([first]) == [A, B]
    assert store.link_asins([second]) == [B, C]
    assert store.link_asins(None) == [A, B, C]
    counts = store.counts(None)
    assert (counts.links, counts.unique_links) == (5, 3)


def test_only_exact_matches_are_exported(store: Store) -> None:
    scan_id = new_scan(store, *(listing(i) for i in range(1, 6)))
    finish(
        store,
        scan_id,
        match(1, A),
        match(2, B, MatchStatus.REVIEW),
        match(3, C, MatchStatus.NOT_FOUND),
        match(4, None, MatchStatus.ERROR),
        match(5, "garbage"),
    )
    assert store.link_asins(None) == [A]


def test_demo_links_stay_out_of_the_overall_export(store: Store) -> None:
    demo = new_scan(store, listing(1), source=Source.DEMO)
    finish(store, demo, match(1, A))
    assert store.link_asins(None) == []
    assert store.link_asins([demo]) == [A]
    assert store.result_count(ResultQuery()) == 0


def test_approve_reject_and_undo(store: Store) -> None:
    scan_id = new_scan(store, listing(1), listing(2))
    finish(store, scan_id, match(1, A, MatchStatus.REVIEW, B), match(2, C))
    one, two = "v1|1|0", "v1|2|0"

    store.decide(one, B, Decision.APPROVED)
    store.decide(two, C, Decision.REJECTED)
    assert store.link_asins(None) == [B]
    row = store.results(ResultQuery(), 0, 10)[0]
    assert (row.asin, row.amazon_title, row.decision) == (B, f"Amazon {B}", Decision.APPROVED)

    store.decide(one, A, Decision.APPROVED)  # changed my mind
    assert store.link_asins(None) == [A]

    store.clear_decision(one)
    store.clear_decision(two)
    assert store.link_asins(None) == [C]
    assert store.results(ResultQuery(), 0, 10)[0].decision is Decision.NONE


def test_settle_all_reviews_and_undo(store: Store) -> None:
    scan_id = new_scan(store, *(listing(n) for n in range(1, 5)))
    exact, unsure = match(1, C), [match(2, A, MatchStatus.REVIEW), match(3, B, MatchStatus.REVIEW)]
    finish(store, scan_id, exact, *unsure)
    before = time.time()
    time.sleep(0.03)  # the clock of Windows moves in steps of up to 16 ms
    finish(store, scan_id, match(4, D, MatchStatus.REVIEW))  # came in while the user was asked
    review = ResultQuery(view=ResultView.REVIEW)

    count, key = store.decide_all([scan_id], Decision.REJECTED, before)
    assert (count, store.link_asins(None), store.result_count(review)) == (2, [C], 1)
    assert store.undo_all(key) == 2
    assert store.result_count(review) == 3

    count, key = store.decide_all([scan_id], Decision.APPROVED, before)
    assert (count, store.link_asins(None)) == (2, [C, A, B])
    time.sleep(0.03)
    store.decide("v1|2|0", A, Decision.REJECTED)  # looked at this one afterwards
    assert store.undo_all(key) == 1
    assert store.link_asins(None) == [C]
    assert store.results(ResultQuery(), 1, 1)[0].decision is Decision.REJECTED
    assert store.decide_all([], Decision.APPROVED, before)[0] == 0


def test_only_known_candidates_can_be_approved(store: Store) -> None:
    scan_id = new_scan(store, listing(1))
    finish(store, scan_id, match(1, A, MatchStatus.REVIEW))
    with pytest.raises(ValueError, match="not one of the candidates"):
        store.decide("v1|1|0", B, Decision.APPROVED)
    with pytest.raises(ValueError, match="not one of the candidates"):
        store.decide("unknown", A, Decision.APPROVED)


def test_user_assigns_a_product_or_skips(store: Store) -> None:
    scan_id = new_scan(store, listing(1), listing(2), listing(3))
    nothing = [match(i, None, MatchStatus.NOT_FOUND) for i in (1, 2)]
    finish(store, scan_id, *nothing, match(3, C, MatchStatus.REVIEW))
    open_rows = ResultQuery(view=ResultView.OPEN)
    assert store.result_count(open_rows) == 3

    store.assign("v1|1|0", A)
    store.skip("v1|2|0")
    store.skip("v1|3|0")
    assert store.result_count(open_rows) == 0
    assert store.link_asins(None) == [A]
    first = store.results(ResultQuery(), 0, 1)[0]
    assert (first.amazon_title, first.decision) == (None, Decision.APPROVED)
    assert first.amazon_url == f"https://www.amazon.de/dp/{A}"

    store.assign("v1|2|0", B)  # found one after all
    assert store.link_asins(None) == [A, B]
    for number in (1, 2, 3):
        store.clear_decision(f"v1|{number}|0")
    assert store.result_count(open_rows) == 3

    with pytest.raises(ValueError, match="no result yet"):
        store.assign("unknown", A)


def test_assigned_and_skipped_carry_over_until_the_listing_changes(store: Store) -> None:
    first = new_scan(store, listing(1), listing(2), listing(3))
    nothing = [match(i, None, MatchStatus.NOT_FOUND) for i in (1, 2, 3)]
    finish(store, first, *nothing)
    store.assign("v1|1|0", A)
    store.skip("v1|2|0")
    store.skip("v1|3|0")
    second = new_scan(store, listing(1), listing(2), listing(3, "Etwas anderes"))
    finish(store, second, *nothing)
    assert store.link_asins([second]) == [A]
    open_rows = store.results(ResultQuery((second,), ResultView.OPEN), 0, 10)
    assert [r.listing_id for r in open_rows] == ["v1|3|0"]


def test_decisions_carry_over_to_the_next_scan(store: Store) -> None:
    first = new_scan(store, listing(1), listing(2), listing(3))
    finish(
        store,
        first,
        match(1, A, MatchStatus.REVIEW),
        match(2, B),
        match(3, C, MatchStatus.REVIEW),
    )
    store.decide("v1|1|0", A, Decision.APPROVED)
    store.decide("v1|2|0", B, Decision.REJECTED)
    store.decide("v1|3|0", C, Decision.APPROVED)

    changed = listing(3, "Jetzt ein anderes Produkt")
    second = new_scan(store, listing(1), listing(2), changed)
    finish(
        store,
        second,
        match(1, A, MatchStatus.REVIEW),
        match(2, B),
        match(3, C, MatchStatus.REVIEW),
    )
    # The third approval was for what the listing sold before.
    assert store.link_asins([second]) == [A]


def test_views_search_and_paging(store: Store) -> None:
    scan_id = new_scan(store, *(listing(i) for i in range(1, 7)), listing(7, "100% Wolle_x"))
    finish(
        store,
        scan_id,
        match(1, A),
        match(2, B, MatchStatus.REVIEW),
        match(3, C, MatchStatus.REVIEW),
        match(4, None, MatchStatus.NOT_FOUND),
        match(5, None, MatchStatus.ERROR),
        match(6, B),
        match(7, None, MatchStatus.NOT_FOUND),
    )
    store.decide("v1|3|0", C, Decision.APPROVED)

    def titles(**query) -> list[str]:
        q = ResultQuery(**query)
        rows = store.results(q, 0, 100)
        assert len(rows) == store.result_count(q)
        return [r.ebay_title.removeprefix("Produkt ") for r in rows]

    assert titles(view=ResultView.LINKS) == ["1", "3", "6"]
    assert titles(view=ResultView.REVIEW) == ["2"]
    assert titles(view=ResultView.OPEN) == ["2", "4", "100% Wolle_x"]
    assert titles(view=ResultView.NOT_FOUND) == ["4", "100% Wolle_x"]
    assert titles(view=ResultView.ERROR) == ["5"]
    assert titles(text="produkt 6") == ["6"]
    assert titles(text=C) == ["3"]
    assert titles(text="100%") == ["100% Wolle_x"]
    assert titles(text="_") == ["100% Wolle_x"]
    assert titles(descending=True)[0] == "100% Wolle_x"
    assert [r.ebay_title for r in store.results(ResultQuery(), 2, 2)] == ["Produkt 3", "Produkt 4"]


def test_details_stay_for_the_next_scan(store: Store) -> None:
    scan_id = new_scan(store, listing(1), listing(2))
    finish(store, scan_id, match(1, A), match(2, B, MatchStatus.REVIEW))
    settled, open_ = store.detail(scan_id, "v1|1|0"), store.detail(scan_id, "v1|2|0")
    assert settled is not None and open_ is not None
    assert settled.listing == listing(1)
    assert settled.result.evidence == match(1, A).evidence
    assert open_.listing == listing(2)


def test_unsearched_is_not_the_same_as_not_found(store: Store) -> None:
    scan_id = new_scan(store, listing(1), listing(2))
    one, two = store.pending(scan_id, 0, 10)
    nothing = [match(i, None, MatchStatus.NOT_FOUND) for i in (1, 2)]
    store.save_results(
        scan_id,
        [
            FinishedListing(one.row, "v1|1|0", one.fingerprint, nothing[0]),
            FinishedListing(two.row, "v1|2|0", two.fingerprint, nothing[1], searched=False),
        ],
        "v1",
    )
    (row,) = store.results(ResultQuery(view=ResultView.NOT_FOUND), 0, 10)
    assert (row.listing_id, row.searched) == ("v1|1|0", True)
    assert [r.searched for r in store.results(ResultQuery(), 0, 10)] == [True, False]
    counts = store.counts(None)
    assert (counts.scanned, counts.unsearched) == (1, 1)


def test_retry_queues_errors_only(store: Store) -> None:
    scan_id = new_scan(store, listing(1), listing(2))
    finish(store, scan_id, match(1, A), match(2, None, MatchStatus.ERROR))
    assert store.requeue(scan_id) == 1
    assert [p.listing for p in store.pending(scan_id, 0, 10)] == [listing(2)]
    assert store.counts([scan_id]).scanned == 1


def test_candidate_cache(store: Store) -> None:
    red, blue = Candidate(A, "Red", gtins=("1",)), Candidate(B, "Blue")
    store.save_candidates("p", "code", {"1": [red, blue], "2": []}, 60)
    assert store.cached_candidates("p", "code", ["1", "2", "3"]) == {"1": [red, blue], "2": []}
    assert store.cached_candidates("other", "code", ["1"]) == {}
    store.save_candidates("p", "code", {"1": [red]}, -1)
    assert store.cached_candidates("p", "code", ["1"]) == {}
    store.purge_expired()
    assert store.cached_candidates("p", "code", ["2"]) == {"2": []}


def test_answers_stay_as_they_were_given(store: Store) -> None:
    """Another search that returns the same product with fewer details changes nothing."""
    by_code, by_title = Candidate(A, "Red", gtins=("1",)), Candidate(A, "Red")
    store.save_candidates("p", "code", {"1": [by_code]}, 60)
    store.save_candidates("p", "keyword", {"red": [by_title]}, 60)
    assert store.cached_candidates("p", "code", ["1"]) == {"1": [by_code]}
    assert store.cached_candidates("p", "keyword", ["red"]) == {"red": [by_title]}


def test_usage_adds_up(store: Store) -> None:
    store.add_usage("ebay", 1, 5, 0)
    store.add_usage("ebay", 1, 2, 0)
    store.add_usage("ebay", 2, 1, 0)
    assert store.usage_today()["ebay"].requests == 8
    assert store.usage_of_scan(1, "ebay").requests == 7
    assert store.usage_of_scan(9, "ebay").requests == 0


def test_removing_a_scan_removes_its_rows(store: Store) -> None:
    scan_id = new_scan(store, listing(1))
    finish(store, scan_id, match(1, A))
    store.delete_scan(scan_id)
    assert store.scans() == []
    assert store.link_asins([scan_id]) == []
    assert store.partitions(scan_id) == []


def test_data_survives_a_killed_process(tmp_path: Path) -> None:
    """Kill the process without closing anything and open the database again."""
    path = tmp_path / "crash.db"
    script = f"""
        import os, sys
        sys.path.insert(0, {str(Path(__file__).parent)!r})
        from sourcefinder.db import Store
        from sourcefinder.models import ScanState
        from test_store import finish, listing, match, new_scan, A
        store = Store({str(path)!r})
        scan_id = new_scan(store, listing(1), listing(2))
        store.update_scan(scan_id, state=ScanState.RUNNING)
        finish(store, scan_id, match(1, A))
        store._db.execute("BEGIN IMMEDIATE")
        store._db.execute("DELETE FROM matches")
        os._exit(7)  # no cleanup of any kind
    """
    done = subprocess.run([sys.executable, "-c", textwrap.dedent(script)], check=False)
    assert done.returncode == 7
    store = Store(path)
    assert store.mark_interrupted() == [1]
    assert store.scan(1).state is ScanState.INTERRUPTED
    assert store.link_asins(None) == [A]
    assert [p.listing for p in store.pending(1, 0, 10)] == [listing(2)]
    store.close()


def test_products_missed_by_the_old_lens_reader_are_searched_again(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    store = Store(path)
    scan_id = new_scan(store, listing(1), listing(2), listing(3))
    missing = [MatchResult(listing(n).listing_id, MatchStatus.NOT_FOUND) for n in (2, 3)]
    finish(store, scan_id, match(1, A), *missing)
    store.skip(listing(3).listing_id)
    for provider in ("google_lens", "amazon_search"):
        store.save_candidates(provider, "image", {"x": []}, 1000)
    store._db.execute("PRAGMA user_version = 4")
    store.close()
    store = Store(path)
    assert (store.counts([scan_id]).exact, store.counts([scan_id]).unsearched) == (1, 1)
    assert store.cached_candidates("google_lens", "image", ["x"]) == {}
    assert store.cached_candidates("amazon_search", "image", ["x"]) == {"x": []}
    assert store.requeue(scan_id, False) == 1
    assert [p.listing for p in store.pending(scan_id, 0, 10)] == [listing(2)]
    store.close()


def test_database_of_a_newer_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "new.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(RuntimeError, match="newer version"):
        Store(path)


def test_products_of_loaded_pages_are_found_by_their_title(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    def product(asin: str, title: str, picture: str = "https://x/1.jpg") -> Candidate:
        return Candidate(asin, title, image_urls=(picture,))

    drill = product(A, "Bosch Professional GSR 12V-15 Akkuschrauber für Metall & Holz")
    others = [product(f"B0{n:08d}", f"Akkuschrauber Set für Holz Nummer {n}") for n in range(50)]
    store.save_products("amazon", [drill, *others, Candidate(B, "GSR ohne Bild")])
    store.save_products("demo", [product(C, "Bosch GSR 12V-15 aus der Demo")])
    words = ["bosch", "gsr", "12v", "15", "akkuschrauber", "gibtesnicht"]
    best, *_ = store.known_products("amazon", words, 0.0)
    assert (best.asin, best.title, best.image_urls) == (A, drill.title, drill.image_urls)
    assert store.known_products("amazon", ["gibtesnicht"], 0.0) == []
    assert store.known_products("amazon", words, time.time() + 1) == []

    # Seen again on another page: known once, with the new picture and the sizes to choose from.
    again = replace(drill, image_urls=("https://x/2.jpg",), attributes={VERSIONS: "Größe"})
    store.save_products("amazon", [again])
    found = [c for c in store.known_products("amazon", ["gsr"], 0.0) if c.asin == A]
    assert found == [replace(again, source="amazon")]
    monkeypatch.setattr("sourcefinder.db.store._KEEP_PRODUCTS", -1.0)
    store.purge_expired()
    assert store.known_products("amazon", words, 0.0) == []
