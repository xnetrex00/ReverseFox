"""All reads and writes of the app's database.

Synchronous and thread-safe. Writes share one connection behind a lock; every reading thread
gets its own connection, so the UI can page through results while the engine writes (WAL).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from enum import IntFlag
from pathlib import Path
from typing import Any
from weakref import WeakSet

from ..identifiers import amazon_url, normalize_asin
from ..models import (
    VERSIONS,
    Candidate,
    Decision,
    Issue,
    Listing,
    MatchResult,
    MatchStatus,
    Partition,
    PartitionStatus,
    ResultQuery,
    ResultRow,
    ResultView,
    ReviewItem,
    ScanState,
    SearchMode,
    Source,
    Usage,
)
from . import codec
from .reuse import Reuse, Step
from .schema import migrate

log = logging.getLogger(__name__)

#: SQLite allows more, but short statements keep the statement cache useful.
_CHUNK = 500
#: Products from result pages may leave the shop, so they are not remembered for ever.
_KEEP_PRODUCTS = 30 * 86_400.0
#: So many words are enough to find a title among hundreds of thousands, within milliseconds.
_RAREST_WORDS = 4
#: Words are left out if so many titles have them, because each title has to be ranked.
_MOST_TITLES = 1000
#: Stored in a rejection that means "nothing fits" instead of "not this product".
_ANY_ASIN = ""
#: What a match says, apart from the scan it belongs to.
_RESULT_COLUMNS = (
    "listing_id, status, confidence, asin, amazon_title, result, error, searched, decision,"
    " link_asin, matcher_version, matched_at"
)
#: Condition on ``e``, the export record of a link: no other scan's export contained it.
_NEW_LINK = "(e.asin IS NULL OR COALESCE(e.scan_id, 0) IN ({scans}))"


@dataclass(frozen=True, slots=True)
class ScanRecord:
    id: int
    source: Source
    demo: bool
    mode: SearchMode
    input_text: str
    seller_ref: str | None
    label: str
    state: ScanState
    message: str
    issue: Issue | None
    discovery_done: bool
    coverage_complete: bool | None
    created_at: datetime
    updated_at: datetime
    #: The first scan of the queue that this one belongs to.
    queue_id: int
    #: Search everything, whatever earlier scans found.
    full: bool


class Look(IntFlag):
    """What a searched listing without a certain match has not been asked for yet.

    Stored in ``matches.searched`` together with ``_SEARCHED``.
    """

    NONE = 0
    #: The listing's own page has not been read.
    PAGE = 2
    #: Its picture has not been searched.
    PICTURE = 4
    #: Its title search is from a version that kept only ten products of the answer.
    TITLE = 8
    #: Only the listing's own page can settle it. Goes with ``PAGE``.
    URGENT = 16


_SEARCHED = 1


@dataclass(frozen=True, slots=True)
class Counts:
    discovered: int = 0
    #: Without the unsearched ones.
    scanned: int = 0
    exact: int = 0
    review: int = 0
    errors: int = 0
    unsearched: int = 0
    #: Rows that go into the export, before deduplication.
    links: int = 0
    unique_links: int = 0
    #: Unique links that no export of another scan contained.
    new_links: int = 0
    #: Results taken over from an earlier scan.
    reused: int = 0
    #: Results that may still get better, and how many of them each ``Look`` can help.
    second_look: int = 0
    looks: Mapping[Look, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PendingListing:
    row: int
    listing: Listing
    fingerprint: str
    #: Unchanged since an earlier scan, so what is stored about it still holds.
    known: bool = False
    #: What is left to ask, if it has a result already, and that result.
    looks: Look = Look.NONE
    result: MatchResult | None = None


@dataclass(frozen=True, slots=True)
class FinishedListing:
    """A result to be stored. ``listing`` is set if enriching changed it."""

    row: int
    listing_id: str
    fingerprint: str
    result: MatchResult
    listing: Listing | None = None
    #: False if the automatic search was not available, so the result says nothing yet.
    searched: bool = True
    #: What could still make the result better.
    looks: Look = Look.NONE


@dataclass(frozen=True, slots=True)
class StoredReview:
    """A result that nobody has decided on, with what is needed to judge it again."""

    row: int
    listing_id: str
    fingerprint: str
    matcher_version: str
    listing: Listing
    result: MatchResult


def _marks(values: Sequence[Any]) -> str:
    return ",".join("?" * len(values))


def _chunks[T](values: Sequence[T], size: int = _CHUNK) -> Iterator[Sequence[T]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


class _Reader:
    """A thread's connection for reading. Only the thread holds it, so it closes when that ends.

    Not the connection itself: it refers to itself and would wait for the garbage collection.
    """

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def __del__(self) -> None:
        self.db.close()


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._local = threading.local()
        self._readers: WeakSet[_Reader] = WeakSet()
        self._closed = False
        #: Grows with everything that changes the counts of a scan at rest.
        self.edits = 0
        #: Words that very many product titles contain, with the number of titles.
        self._common_words: dict[str, int] = {}
        self._db = self._connect()
        try:
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute("PRAGMA synchronous = NORMAL")
            self._db.execute("PRAGMA foreign_keys = ON")
            migrate(self._db)
        except BaseException:
            self._db.close()  # Windows does not let anyone move a file that is still open
            raise

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA temp_store = MEMORY")
            db.execute("PRAGMA cache_size = -16000")
        except BaseException:
            db.close()
            raise
        return db

    @contextmanager
    def _write(self, *, edit: bool = False) -> Iterator[sqlite3.Connection]:
        """One transaction: everything inside is stored, or nothing."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            self.edits += edit

    @property
    def _read(self) -> sqlite3.Connection:
        reader: _Reader | None = getattr(self._local, "reader", None)
        if reader is None:
            reader = _Reader(self._connect())
            reader.db.execute("PRAGMA query_only = ON")
            self._local.reader = reader
            with self._lock:
                self._readers.add(reader)
        return reader.db

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for reader in list(self._readers):
                reader.db.close()
            self._db.execute("PRAGMA optimize")
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._db.close()

    # ----------------------------------------------------------------- scans

    def create_scan(
        self,
        source: Source,
        input_text: str,
        label: str,
        mode: SearchMode = SearchMode.CASCADE,
        queue_id: int | None = None,
        full: bool = False,
    ) -> int:
        """Add a scan to a queue. Without ``queue_id`` it is the first of a new one."""
        now = time.time()
        with self._write() as db:
            cursor = db.execute(
                "INSERT INTO scans"
                " (source, demo, mode, input_text, label, state, full_scan, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    source,
                    source is Source.DEMO,
                    mode,
                    input_text,
                    label,
                    ScanState.QUEUED,
                    full,
                    now,
                    now,
                ),
            )
            scan_id = cursor.lastrowid
            assert scan_id is not None
            db.execute("UPDATE scans SET queue_id = ? WHERE id = ?", (queue_id or scan_id, scan_id))
        return scan_id

    def update_scan(self, scan_id: int, **fields: Any) -> None:
        """Set columns of a scan, for example ``state=ScanState.PAUSED``."""
        names = ", ".join(f"{name} = ?" for name in fields)
        with self._write() as db:
            db.execute(
                f"UPDATE scans SET {names}, updated_at = ? WHERE id = ?",
                (*fields.values(), time.time(), scan_id),
            )

    def scan(self, scan_id: int) -> ScanRecord:
        row = self._read.execute("SELECT * FROM scans WHERE id = ?", (scan_id,)).fetchone()
        if row is None:
            raise KeyError(scan_id)
        return self._scan_record(row)

    def scans(self) -> list[ScanRecord]:
        rows = self._read.execute("SELECT * FROM scans ORDER BY id DESC")
        return [self._scan_record(r) for r in rows]

    def outdated_scans(self) -> set[int]:
        """Scans that a newer one of the same store has replaced.

        That takes as long as the newer one needs to read the store, because it takes over what
        is known on the way. A full scan replaces the others only when it is complete.
        """
        rows = self._read.execute(
            "SELECT id FROM scans s WHERE EXISTS (SELECT 1 FROM scans n WHERE n.id > s.id"
            " AND n.source = s.source AND n.seller_ref = s.seller_ref COLLATE NOCASE"
            " AND n.discovery_done AND (n.state = ? OR NOT n.full_scan))",
            (ScanState.COMPLETED,),
        )
        return {r["id"] for r in rows}

    @staticmethod
    def _scan_record(r: sqlite3.Row) -> ScanRecord:
        coverage, label = r["coverage_complete"], r["label"]
        if "/" in label and r["seller_ref"]:
            label = r["seller_ref"]  # still the address that was entered
        return ScanRecord(
            id=r["id"],
            source=Source(r["source"]),
            demo=bool(r["demo"]),
            mode=SearchMode(r["mode"]),
            input_text=r["input_text"],
            seller_ref=r["seller_ref"],
            label=label,
            state=ScanState(r["state"]),
            message=r["message"],
            issue=Issue(r["issue"]) if r["issue"] else None,
            discovery_done=bool(r["discovery_done"]),
            coverage_complete=None if coverage is None else bool(coverage),
            created_at=datetime.fromtimestamp(r["created_at"], UTC),
            updated_at=datetime.fromtimestamp(r["updated_at"], UTC),
            queue_id=r["queue_id"],
            full=bool(r["full_scan"]),
        )

    def delete_scan(self, scan_id: int) -> None:
        with self._write() as db:
            db.execute("DELETE FROM scans WHERE id = ?", (scan_id,))

    def mark_interrupted(self) -> list[int]:
        """Call once at start: scans that were active when the app died become resumable."""
        active = [s.value for s in ScanState if s.is_active]
        with self._write() as db:
            rows = db.execute(
                f"SELECT id FROM scans WHERE state IN ({_marks(active)})", active
            ).fetchall()
            # After a crash, the last result says until when the scan ran.
            db.executemany(
                "UPDATE scans SET state = ?, issue = NULL, message = ?, updated_at ="
                " MAX(updated_at, COALESCE((SELECT matched_at FROM matches WHERE scan_id = scans.id"
                " ORDER BY id DESC LIMIT 1), 0)) WHERE id = ?",
                [
                    (ScanState.INTERRUPTED, "SourceFinder was closed during this scan.", r["id"])
                    for r in rows
                ],
            )
        return [r["id"] for r in rows]

    # ----------------------------------------------------------------- discovery

    def save_page(
        self,
        scan_id: int,
        listings: Iterable[Listing],
        partition: Partition,
        max_age: int | None = None,
        reuse: Reuse | None = None,
    ) -> int:
        """Store a page and its partition state together. Returns how many listings are new.

        With ``reuse``, listings that an earlier scan has settled get its result right away.
        """
        expires = None if max_age is None else time.time() + max_age
        with self._write() as db:
            last_row = db.execute("SELECT COALESCE(MAX(id), 0) FROM listings").fetchone()[0]
            before = db.total_changes
            db.executemany(
                "INSERT OR IGNORE INTO listings"
                " (scan_id, listing_id, title, url, payload, fingerprint, expires_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    (
                        scan_id,
                        x.listing_id,
                        x.title,
                        x.url,
                        codec.dump_listing(x),
                        codec.fingerprint(x),
                        expires,
                    )
                    for x in listings
                ),
            )
            added = db.total_changes - before
            if reuse is not None:
                self._take_over(db, scan_id, last_row, reuse)
            db.execute(
                "INSERT INTO partitions"
                " (scan_id, key, status, expected, retrieved, cursor, parent, detail)"
                " VALUES (?,?,?,?,?,?,?,?)"
                " ON CONFLICT (scan_id, key) DO UPDATE SET status = excluded.status,"
                " expected = excluded.expected, retrieved = excluded.retrieved,"
                " cursor = excluded.cursor, parent = excluded.parent, detail = excluded.detail",
                (
                    scan_id,
                    partition.key,
                    partition.status,
                    partition.expected,
                    partition.retrieved,
                    partition.cursor,
                    partition.parent,
                    partition.detail,
                ),
            )
        return added

    def _take_over(self, db: sqlite3.Connection, scan_id: int, last_row: int, reuse: Reuse) -> None:
        """Use what earlier scans know about the listings stored after ``last_row``."""
        rows = db.execute(
            "SELECT id, listing_id, fingerprint, payload FROM listings"
            " WHERE scan_id = ? AND id > ?",
            (scan_id, last_row),
        ).fetchall()
        steps: Counter[str] = Counter()
        for chunk in _chunks(rows):
            earlier: dict[str, list[sqlite3.Row]] = {}
            for r in db.execute(
                "SELECT m.id, m.listing_row, m.listing_id, m.status, m.searched, m.decision,"
                " m.matcher_version, m.matched_at, l.fingerprint"
                " FROM matches m JOIN listings l ON l.id = m.listing_row"
                " JOIN scans s ON s.id = m.scan_id"
                f" WHERE m.listing_id IN ({_marks(chunk)}) AND m.scan_id != ? AND s.source = ?"
                " ORDER BY m.id DESC",
                (*(row["listing_id"] for row in chunk), scan_id, reuse.source),
            ):
                earlier.setdefault(r["listing_id"], []).append(r)
            for row in chunk:
                if not (known := earlier.get(row["listing_id"])):
                    steps["new"] += 1
                    continue
                listing = codec.load_listing(row["payload"])
                same = [r for r in known if r["fingerprint"] == row["fingerprint"]]
                if not same:
                    old = self._stored_listing(db, known[0]["listing_row"])
                    steps[f"changed {codec.changed_part(old, listing)}"] += 1
                    continue
                match, step = reuse.choose(same)
                steps[step.name.lower().replace("_", " ")] += 1
                listing = codec.with_details(
                    listing, self._stored_listing(db, match["listing_row"])
                )
                db.execute(
                    "UPDATE listings SET payload = ?, done = ?, due = ?, known = ? WHERE id = ?",
                    (
                        codec.dump_listing(listing),
                        step is Step.TAKE_OVER,
                        step is Step.SEARCH_AGAIN,
                        step is Step.DECIDE_AGAIN,
                        row["id"],
                    ),
                )
                if step is Step.TAKE_OVER:
                    # The fingerprint is the same, so the user's decision applies as it stands.
                    db.execute(
                        f"INSERT INTO matches (listing_row, scan_id, reused, {_RESULT_COLUMNS})"
                        f" SELECT ?, ?, 1, {_RESULT_COLUMNS} FROM matches WHERE id = ?",
                        (row["id"], scan_id, match["id"]),
                    )
        if steps:
            summary = ", ".join(f"{n} {step}" for step, n in steps.most_common())
            log.info("Scan %d, %d listings: %s", scan_id, len(rows), summary)

    @staticmethod
    def _stored_listing(db: sqlite3.Connection, row: int) -> Listing:
        payload = db.execute("SELECT payload FROM listings WHERE id = ?", (row,)).fetchone()[0]
        return codec.load_listing(payload)

    def partitions(self, scan_id: int) -> list[Partition]:
        rows = self._read.execute(
            "SELECT * FROM partitions WHERE scan_id = ? ORDER BY rowid", (scan_id,)
        )
        return [
            Partition(
                key=r["key"],
                status=PartitionStatus(r["status"]),
                expected=r["expected"],
                retrieved=r["retrieved"],
                cursor=r["cursor"],
                parent=r["parent"],
                detail=r["detail"],
            )
            for r in rows
        ]

    # ----------------------------------------------------------------- work queue

    def pending(
        self, scan_id: int, after_row: int, limit: int, due: bool | None = None
    ) -> list[PendingListing]:
        """Next unprocessed listings, in the order they were found.

        ``due`` picks those without a match that get another search only because the last one is
        long ago, or all but those.
        """
        which = "" if due is None else f" AND due = {int(due)}"
        rows = self._read.execute(
            "SELECT id, payload, fingerprint, known FROM listings"
            f" WHERE scan_id = ? AND done = 0{which} AND id > ? ORDER BY id LIMIT ?",
            (scan_id, after_row, limit),
        )
        return [
            PendingListing(
                r["id"], codec.load_listing(r["payload"]), r["fingerprint"], bool(r["known"])
            )
            for r in rows
        ]

    def open_looks(self, scan_id: int, look: Look, limit: int) -> list[PendingListing]:
        """Results that ``look`` may still improve, the most promising ones first.

        A cheap title search comes before the pages of the other sites.
        """
        first = "" if look is Look.TITLE else f" AND NOT m.searched & {int(Look.TITLE)}"
        rows = self._read.execute(
            "SELECT m.*, l.payload, l.fingerprint, l.known"
            " FROM (SELECT listing_row, listing_id, status, confidence, error, result, searched"
            " FROM matches m WHERE scan_id = ?"
            " AND decision = 'none' AND status IN ('review', 'not_found')"
            f" AND searched & ?{first}"
            f" ORDER BY searched & {int(Look.URGENT)} DESC, status = 'review' DESC,"
            " confidence DESC, id LIMIT ?) m"
            " JOIN listings l ON l.id = m.listing_row",
            (scan_id, int(look), limit),
        )
        return [
            PendingListing(
                r["listing_row"],
                codec.load_listing(r["payload"]),
                r["fingerprint"],
                bool(r["known"]),
                Look(r["searched"] & ~_SEARCHED),
                codec.load_result(
                    r["listing_id"], r["status"], r["confidence"], r["error"], r["result"]
                ),
            )
            for r in rows
        ]

    def close_look(self, row: int, look: Look) -> None:
        """This ``look`` cannot be taken. The result stays as it is."""
        with self._write() as db:
            db.execute(
                "UPDATE matches SET searched = searched & ~? WHERE listing_row = ?",
                (int(look), row),
            )

    def save_details(self, row: int, listing: Listing) -> None:
        """What the listing's own page has told, before there is a result."""
        with self._write() as db:
            db.execute(
                "UPDATE listings SET payload = ? WHERE id = ?", (codec.dump_listing(listing), row)
            )

    def save_results(
        self, scan_id: int, finished: Sequence[FinishedListing], matcher_version: str
    ) -> None:
        now = time.time()
        with self._write() as db:
            decisions = self._decisions(db, [f.listing_id for f in finished])
            for f in finished:
                asin, title, decision, link = _effective(
                    f.result, decisions.get(f.listing_id, ()), f.fingerprint
                )
                db.execute(
                    f"INSERT INTO matches (listing_row, scan_id, {_RESULT_COLUMNS})"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT (listing_row) DO UPDATE SET status = excluded.status,"
                    " confidence = excluded.confidence, asin = excluded.asin,"
                    " amazon_title = excluded.amazon_title, result = excluded.result,"
                    " error = excluded.error, searched = excluded.searched,"
                    " decision = excluded.decision,"
                    " link_asin = excluded.link_asin, matcher_version = excluded.matcher_version,"
                    " matched_at = excluded.matched_at, reused = 0",
                    (
                        f.row,
                        scan_id,
                        f.listing_id,
                        f.result.status,
                        f.result.confidence,
                        asin,
                        title,
                        codec.dump_result(f.result),
                        f.result.error,
                        (_SEARCHED | f.looks) if f.searched else 0,
                        decision,
                        link,
                        matcher_version,
                        now,
                    ),
                )
                # The details stay: they spare the next scan of the store the listing's page.
                payload = None if f.listing is None else codec.dump_listing(f.listing)
                db.execute(
                    "UPDATE listings SET done = 1, payload = COALESCE(?, payload) WHERE id = ?",
                    (payload, f.row),
                )

    def reviews_of_other_rules(self, rules: str, after_row: int, limit: int) -> list[StoredReview]:
        """Results open for review, in the latest scans, that were not judged by ``rules``."""
        return self._of_other_rules("m.status = 'review'", rules, after_row, limit)

    def matches_of_other_rules(self, rules: str, after_row: int, limit: int) -> list[StoredReview]:
        """The same for exact matches that no user has confirmed."""
        return self._of_other_rules("m.status = 'exact'", rules, after_row, limit)

    def _of_other_rules(
        self, which: str, rules: str, after_row: int, limit: int
    ) -> list[StoredReview]:
        where, values = self._where(ResultQuery(None))
        where += f" AND {which} AND m.decision = 'none'"
        rows = self._read.execute(
            "SELECT m.*, l.payload, l.fingerprint, l.title, l.url FROM matches m"
            f" JOIN listings l ON l.id = m.listing_row WHERE {where} AND m.id > ?"
            " AND substr(m.matcher_version, 1, ?) != ? ORDER BY m.id LIMIT ?",
            (*values, after_row, len(rules) + 1, f"{rules}|", limit),
        )
        return [
            StoredReview(
                row=r["id"],
                listing_id=r["listing_id"],
                fingerprint=r["fingerprint"],
                matcher_version=r["matcher_version"],
                listing=codec.load_listing(r["payload"]),
                result=self._result(r),
            )
            for r in rows
        ]

    def save_rechecked(
        self, rules: str, judged: Sequence[tuple[StoredReview, MatchResult]]
    ) -> set[int]:
        """Replace results that ``rules`` have judged again.

        Returns the scans that got links or lost some.

        What was open for review never becomes "not found" this way. Results that a scan or the
        user has changed in the meantime stay as they are.
        """
        scans: set[int] = set()
        with self._write(edit=True) as db:
            decisions = self._decisions(db, [old.listing_id for old, _ in judged])
            for old, new in judged:
                kept = new if new.status in (MatchStatus.EXACT, MatchStatus.REVIEW) else old.result
                asin, title, decision, link = _effective(
                    kept, decisions.get(old.listing_id, ()), old.fingerprint
                )
                version = f"{rules}|{old.matcher_version.partition('|')[2]}"
                saved = db.execute(
                    "UPDATE matches SET status = ?, confidence = ?, asin = ?, amazon_title = ?,"
                    " result = ?, decision = ?, link_asin = ?, matcher_version = ?, matched_at = ?"
                    " WHERE id = ? AND matcher_version = ? AND status IN ('review', 'exact')"
                    " AND decision = 'none' RETURNING scan_id",
                    (
                        kept.status,
                        kept.confidence,
                        asin,
                        title,
                        codec.dump_result(kept),
                        decision,
                        link,
                        version,
                        time.time(),
                        old.row,
                        old.matcher_version,
                    ),
                ).fetchone()
                had_link = old.result.status is MatchStatus.EXACT
                if saved is not None and (link is not None) != had_link:
                    scans.add(saved["scan_id"])
        return scans

    def requeue(self, scan_id: int, errors: bool = True) -> int:
        """Queue unsearched and failed listings again, unless the user has settled them."""
        unfinished = "(searched = 0 AND link_asin IS NULL)"
        if errors:
            unfinished = f"({unfinished} OR status = 'error')"
        which = f"scan_id = ? AND decision = 'none' AND {unfinished}"
        with self._write(edit=True) as db:
            count = db.execute(
                "UPDATE listings SET done = 0 WHERE id IN"
                f" (SELECT listing_row FROM matches WHERE {which})",
                (scan_id,),
            ).rowcount
            db.execute(f"DELETE FROM matches WHERE {which}", (scan_id,))
        return count

    # ----------------------------------------------------------------- candidate cache

    def save_candidates(
        self,
        provider: str,
        kind: str,
        found: Mapping[str, Sequence[Candidate]],
        max_age: float,
    ) -> None:
        """Remember what a lookup returned, including that it returned nothing."""
        now = time.time()
        with self._write() as db:
            db.executemany(
                "INSERT OR REPLACE INTO answers"
                " (provider, kind, key, candidates, stored_at, expires_at) VALUES (?,?,?,?,?,?)",
                (
                    (provider, kind, key, codec.dump_candidates(candidates), now, now + max_age)
                    for key, candidates in found.items()
                ),
            )

    def cached_candidates(
        self, provider: str, kind: str, keys: Sequence[str], since: float = 0.0
    ) -> dict[str, list[Candidate]]:
        """Answers given after ``since``, by key. Keys without one are missing in the result."""
        now = time.time()
        answers: dict[str, list[Candidate]] = {}
        for chunk in _chunks(keys):
            for r in self._read.execute(
                "SELECT key, candidates FROM answers WHERE provider = ? AND kind = ?"
                f" AND key IN ({_marks(chunk)}) AND expires_at > ? AND stored_at >= ?",
                (provider, kind, *chunk, now, since),
            ):
                answers[r["key"]] = codec.load_candidates(r["candidates"])
        return answers

    def save_products(self, provider: str, products: Sequence[Candidate]) -> None:
        """Remember what a result page showed, for ``known_products``."""
        now = time.time()
        with self._write() as db:
            for p in products:
                if not p.title or not p.image_urls:
                    continue
                choice = p.attributes.get(VERSIONS, "")
                values = (p.image_urls[0], choice, now, provider, p.asin)
                if db.execute(
                    "UPDATE products SET picture = ?, choice = ?, seen_at = ?"
                    " WHERE provider = ? AND asin = ?",
                    values,
                ).rowcount:
                    continue
                row = db.execute(
                    "INSERT INTO products (picture, choice, seen_at, provider, asin, title)"
                    " VALUES (?,?,?,?,?,?)",
                    (*values, p.title),
                ).lastrowid
                db.execute("INSERT INTO product_words (rowid, title) VALUES (?,?)", (row, p.title))

    def known_products(
        self, provider: str, words: Sequence[str], since: float, limit: int = 10
    ) -> list[Candidate]:
        """Products from result pages loaded after ``since`` whose titles are close to ``words``.

        Looks for the rarest words only: they tell the most, and common ones would take long.
        """
        counted = []
        for word in dict.fromkeys(words):
            count = self._common_words.get(word)
            if count is None:
                row = self._read.execute(
                    "SELECT doc FROM product_terms WHERE term = ?", (word,)
                ).fetchone()
                count = row["doc"] if row is not None else 0
                if count > _MOST_TITLES:  # it will stay common, and counting it takes long
                    self._common_words[word] = count
            if count:
                counted.append((count, word))
        rarest, titles = [], 0
        for count, word in sorted(counted)[:_RAREST_WORDS]:
            titles += count
            if titles > _MOST_TITLES:
                break
            rarest.append(f'"{word}"')
        if not rarest:
            return []
        rows = self._read.execute(
            "SELECT p.asin, p.title, p.picture, p.choice FROM product_words w JOIN products p"
            " ON p.id = w.rowid WHERE product_words MATCH ? AND p.provider = ? AND p.seen_at >= ?"
            " ORDER BY w.rank LIMIT ?",
            (" OR ".join(rarest), provider, since, limit),
        )
        return [
            Candidate(
                r["asin"],
                r["title"],
                image_urls=(r["picture"],),
                attributes={VERSIONS: r["choice"]} if r["choice"] else {},
                source=provider,
            )
            for r in rows
        ]

    def purge_expired(self) -> None:
        """Drop provider data that has reached the end of its permitted storage time.

        Listings keep what identifies the result (id, title, link); details go.
        """
        now = time.time()
        with self._write() as db:
            old = now - _KEEP_PRODUCTS
            db.execute(
                "INSERT INTO product_words (product_words, rowid, title)"
                " SELECT 'delete', id, title FROM products WHERE seen_at < ?",
                (old,),
            )
            db.execute("DELETE FROM products WHERE seen_at < ?", (old,))
            db.execute("DELETE FROM answers WHERE expires_at <= ?", (now,))
            db.execute(
                "UPDATE listings SET payload = '{}', expires_at = NULL"
                " WHERE done = 1 AND expires_at <= ?",
                (now,),
            )

    # ----------------------------------------------------------------- decisions

    @staticmethod
    def _decisions(
        db: sqlite3.Connection, listing_ids: Sequence[str]
    ) -> dict[str, list[sqlite3.Row]]:
        found: dict[str, list[sqlite3.Row]] = {}
        for chunk in _chunks(listing_ids):
            for r in db.execute(
                f"SELECT * FROM decisions WHERE listing_id IN ({_marks(chunk)})", chunk
            ):
                found.setdefault(r["listing_id"], []).append(r)
        return found

    def decide(self, listing_id: str, asin: str, decision: Decision) -> None:
        """Record the user's choice and apply it to the listing's results in every scan."""
        asin = normalize_asin(asin) or ""
        with self._write(edit=True) as db:
            matches = self._matches_of(db, listing_id)
            known = {
                c.asin: c.title
                for m in matches
                for c in (self._result(m).candidate, *self._result(m).alternatives)
                if c is not None
            }
            if asin not in known:
                raise ValueError("This product is not one of the candidates of the listing.")
            self._record(db, matches[-1], asin, decision, known[asin])

    def assign(self, listing_id: str, asin: str) -> None:
        """Approve a product that the user found without the app's help."""
        with self._write(edit=True) as db:
            self._record(db, self._last_match(db, listing_id), asin, Decision.APPROVED, None)

    def skip(self, listing_id: str) -> None:
        with self._write(edit=True) as db:
            self._record(db, self._last_match(db, listing_id), _ANY_ASIN, Decision.REJECTED, None)

    def decide_all(
        self, scan_ids: Sequence[int] | None, decision: Decision, before: float
    ) -> tuple[int, float]:
        """Settle every uncertain result that was there at the time ``before``.

        Rejecting means that nothing fits, which holds until the listing changes. Returns the
        number of listings and the key for ``undo_all``.
        """
        scope = None if scan_ids is None else tuple(scan_ids)
        where, values = self._where(ResultQuery(scope, ResultView.REVIEW))
        with self._write(edit=True) as db:
            rows = db.execute(
                "SELECT m.listing_id, m.asin, m.amazon_title, l.fingerprint FROM matches m"
                f" JOIN listings l ON l.id = m.listing_row WHERE {where} AND m.asin IS NOT NULL"
                " AND m.matched_at <= ? ORDER BY m.id",
                (*values, before),
            ).fetchall()
            latest = {r["listing_id"]: r for r in rows}
            now = time.time()
            for match in latest.values():
                if decision is Decision.APPROVED:
                    self._record(db, match, match["asin"], decision, match["amazon_title"], now)
                else:
                    self._record(db, match, _ANY_ASIN, decision, None, now)
        return len(latest), now

    def undo_all(self, key: float) -> int:
        """Take back what one ``decide_all`` did, except where the user has decided anew."""
        with self._write(edit=True) as db:
            rows = db.execute(
                "SELECT listing_id FROM decisions WHERE decided_at = ?", (key,)
            ).fetchall()
            db.execute("DELETE FROM decisions WHERE decided_at = ?", (key,))
            for r in rows:
                self._apply_decisions(db, r["listing_id"])
        return len(rows)

    def _last_match(self, db: sqlite3.Connection, listing_id: str) -> sqlite3.Row:
        if not (matches := self._matches_of(db, listing_id)):
            raise ValueError("This listing has no result yet.")
        return matches[-1]

    def _record(
        self,
        db: sqlite3.Connection,
        match: sqlite3.Row,
        asin: str,
        decision: Decision,
        title: str | None,
        now: float | None = None,
    ) -> None:
        listing_id = match["listing_id"]
        # One approval at a time, and a new choice replaces an earlier "nothing fits".
        db.execute(
            "DELETE FROM decisions WHERE listing_id = ? AND (asin = ? OR decision = ?)",
            (listing_id, _ANY_ASIN, Decision.APPROVED),
        )
        db.execute(
            "INSERT OR REPLACE INTO decisions VALUES (?,?,?,?,?,?)",
            (listing_id, asin, decision, title, match["fingerprint"], now or time.time()),
        )
        self._apply_decisions(db, listing_id)

    def clear_decision(self, listing_id: str) -> None:
        with self._write(edit=True) as db:
            db.execute("DELETE FROM decisions WHERE listing_id = ?", (listing_id,))
            self._apply_decisions(db, listing_id)

    @staticmethod
    def _matches_of(db: sqlite3.Connection, listing_id: str) -> list[sqlite3.Row]:
        return db.execute(
            "SELECT m.*, l.fingerprint FROM matches m JOIN listings l ON l.id = m.listing_row"
            " WHERE m.listing_id = ? ORDER BY m.id",
            (listing_id,),
        ).fetchall()

    @staticmethod
    def _result(r: sqlite3.Row) -> MatchResult:
        return codec.load_result(
            r["listing_id"], r["status"], r["confidence"], r["error"], r["result"]
        )

    def _apply_decisions(self, db: sqlite3.Connection, listing_id: str) -> None:
        decisions = self._decisions(db, [listing_id]).get(listing_id, ())
        for m in self._matches_of(db, listing_id):
            asin, title, decision, link = _effective(self._result(m), decisions, m["fingerprint"])
            db.execute(
                "UPDATE matches SET asin = ?, amazon_title = ?, decision = ?, link_asin = ?"
                " WHERE id = ?",
                (asin, title, decision, link, m["id"]),
            )

    # ----------------------------------------------------------------- results

    def _scope(self, scan_ids: Sequence[int] | None) -> tuple[str, list[int]]:
        """SQL condition on ``m.scan_id``. None means the latest scan of every real store."""
        if scan_ids is None:
            real = [r["id"] for r in self._read.execute("SELECT id FROM scans WHERE demo = 0")]
            outdated = self.outdated_scans()
            scan_ids = [scan_id for scan_id in real if scan_id not in outdated]
        return f"m.scan_id IN ({_marks(scan_ids)})", list(scan_ids)

    def _where(self, query: ResultQuery) -> tuple[str, list[Any]]:
        where, params = self._scope(query.scan_ids)
        values: list[Any] = list(params)
        match query.view:
            case ResultView.LINKS:
                where += " AND m.link_asin IS NOT NULL"
            case ResultView.REVIEW:
                where += " AND m.status = 'review' AND m.decision = 'none'"
            case ResultView.OPEN:
                where += " AND m.status IN ('review', 'not_found') AND m.decision = 'none'"
            case ResultView.NOT_FOUND:
                where += " AND m.status = 'not_found' AND m.searched"
            case ResultView.ERROR:
                where += " AND m.status = 'error'"
        if text := query.text.strip():
            escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where += (
                " AND (l.title LIKE ? ESCAPE '\\' OR m.amazon_title LIKE ? ESCAPE '\\'"
                " OR m.asin LIKE ? ESCAPE '\\')"
            )
            values += [f"%{escaped}%"] * 3
        return where, values

    def results(self, query: ResultQuery, offset: int, limit: int) -> list[ResultRow]:
        where, values = self._where(query)
        direction = "DESC" if query.descending else "ASC"
        order = (
            f"m.confidence {direction}, m.id"
            if query.sort == "confidence"
            else (f"m.id {direction}")
        )
        rows = self._read.execute(
            "SELECT m.*, l.title, l.url FROM matches m JOIN listings l ON l.id = m.listing_row"
            f" WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
            (*values, limit, offset),
        )
        return [self._result_row(r) for r in rows]

    def result_count(self, query: ResultQuery) -> int:
        where, values = self._where(query)
        join = " JOIN listings l ON l.id = m.listing_row" if query.text.strip() else ""
        sql = f"SELECT COUNT(*) FROM matches m{join} WHERE {where}"
        count: int = self._read.execute(sql, values).fetchone()[0]
        return count

    @staticmethod
    def _result_row(r: sqlite3.Row) -> ResultRow:
        return ResultRow(
            row_id=r["id"],
            scan_id=r["scan_id"],
            listing_id=r["listing_id"],
            ebay_title=r["title"],
            ebay_url=r["url"],
            asin=r["asin"],
            amazon_title=r["amazon_title"],
            amazon_url=amazon_url(r["asin"]) if r["asin"] else None,
            confidence=r["confidence"],
            status=MatchStatus(r["status"]),
            decision=Decision(r["decision"]),
            error=r["error"],
            searched=bool(r["searched"]),
        )

    def detail(self, scan_id: int, listing_id: str) -> ReviewItem | None:
        r = self._read.execute(
            "SELECT m.*, l.title, l.url, l.payload FROM listings l"
            " JOIN matches m ON m.listing_row = l.id WHERE l.scan_id = ? AND l.listing_id = ?",
            (scan_id, listing_id),
        ).fetchone()
        if r is None:
            return None
        return ReviewItem(
            row=self._result_row(r),
            listing=replace(
                codec.load_listing(r["payload"]),
                listing_id=r["listing_id"],
                title=r["title"],
                url=r["url"],
            ),
            result=self._result(r),
        )

    def counts(self, scan_ids: Sequence[int] | None) -> Counts:
        where, values = self._scope(scan_ids)
        db = self._read
        by_status: dict[str, int] = {}
        review = unsearched = second_look = 0
        looks: Counter[Look] = Counter()
        for r in db.execute(
            "SELECT m.status, m.decision, m.searched, COUNT(*) AS n FROM matches m"
            f" WHERE {where} GROUP BY m.status, m.decision, m.searched",
            values,
        ):
            by_status[r["status"]] = by_status.get(r["status"], 0) + r["n"]
            if r["decision"] != Decision.NONE:
                continue
            if r["status"] == MatchStatus.REVIEW:
                review += r["n"]
            if r["status"] not in (MatchStatus.REVIEW, MatchStatus.NOT_FOUND):
                continue
            if not r["searched"]:
                unsearched += r["n"]
            elif left := Look(r["searched"] & ~_SEARCHED):
                second_look += r["n"]
                looks.update({look: r["n"] for look in left})
        links = db.execute(
            f"SELECT COUNT(m.link_asin), COUNT(DISTINCT m.link_asin) FROM matches m"
            f" WHERE {where} AND m.link_asin IS NOT NULL",
            values,
        ).fetchone()
        old_links = db.execute(
            "SELECT COUNT(DISTINCT m.link_asin) FROM matches m"
            " JOIN exported_asins e ON e.asin = m.link_asin"
            f" WHERE {where} AND NOT {_NEW_LINK.format(scans=_marks(values))}",
            (*values, *values),
        ).fetchone()[0]
        reused = db.execute(
            f"SELECT COUNT(*) FROM matches m WHERE {where} AND m.reused", values
        ).fetchone()[0]
        discovered = db.execute(
            f"SELECT COUNT(*) FROM listings m WHERE {where}", values
        ).fetchone()[0]
        return Counts(
            discovered=discovered,
            scanned=sum(by_status.values()) - unsearched,
            exact=by_status.get(MatchStatus.EXACT, 0),
            review=review,
            errors=by_status.get(MatchStatus.ERROR, 0),
            unsearched=unsearched,
            links=links[0],
            unique_links=links[1],
            new_links=links[1] - old_links,
            reused=reused,
            second_look=second_look,
            looks=looks,
        )

    def link_asins(self, scan_ids: Sequence[int] | None, only_new: bool = False) -> list[str]:
        """ASINs to export, each once, in the order they were first found.

        ``only_new`` leaves out what an export of another scan contained. Exporting the same
        scan twice therefore gives the same links.
        """
        where, values = self._scope(scan_ids)
        if only_new:
            where += f" AND {_NEW_LINK.format(scans=_marks(values))}"
            values = values * 2
        rows = self._read.execute(
            "SELECT m.link_asin FROM matches m LEFT JOIN exported_asins e ON e.asin = m.link_asin"
            f" WHERE {where} AND m.link_asin IS NOT NULL"
            " GROUP BY m.link_asin ORDER BY MIN(m.id)",
            values,
        )
        return [r["link_asin"] for r in rows]

    def mark_exported(self, asins: Sequence[str], scan_ids: Sequence[int] | None) -> None:
        """Remember an export of ``scan_ids``, and for each ASIN the scan it first came from."""
        now = time.time()
        where, values = self._scope(scan_ids)
        with self._write(edit=True) as db:
            db.executemany(
                "INSERT INTO exported_asins (asin, first_exported_at, last_exported_at, scan_id)"
                " VALUES (?, ?, ?,"
                f" (SELECT MIN(m.scan_id) FROM matches m WHERE {where} AND m.link_asin = ?))"
                " ON CONFLICT (asin) DO UPDATE SET last_exported_at = excluded.last_exported_at",
                ((a, now, now, *values, a) for a in asins),
            )

    # ----------------------------------------------------------------- usage

    def add_usage(self, provider: str, scan_id: int, requests: int, tokens: int) -> None:
        with self._write() as db:
            db.execute(
                "INSERT INTO provider_usage VALUES (?,?,?,?,?)"
                " ON CONFLICT (day, provider, scan_id) DO UPDATE SET"
                " requests = requests + excluded.requests, tokens = tokens + excluded.tokens",
                (date.today().isoformat(), provider, scan_id, requests, tokens),
            )

    def usage_today(self) -> dict[str, Usage]:
        rows = self._read.execute(
            "SELECT provider, SUM(requests) AS requests, SUM(tokens) AS tokens"
            " FROM provider_usage WHERE day = ? GROUP BY provider",
            (date.today().isoformat(),),
        )
        return {r["provider"]: Usage(r["provider"], r["requests"], r["tokens"]) for r in rows}

    def usage_of_scan(self, scan_id: int, provider: str) -> Usage:
        r = self._read.execute(
            "SELECT COALESCE(SUM(requests), 0) AS requests, COALESCE(SUM(tokens), 0) AS tokens"
            " FROM provider_usage WHERE scan_id = ? AND provider = ?",
            (scan_id, provider),
        ).fetchone()
        return Usage(provider, r["requests"], r["tokens"])


def _effective(
    result: MatchResult, decisions: Iterable[sqlite3.Row], fingerprint: str
) -> tuple[str | None, str | None, Decision, str | None]:
    """Combine the matcher's result with the user's decisions.

    Returns the ASIN and title to show, the decision that applies, and the ASIN to export.
    Approving and skipping hold only while the listing is unchanged; rejecting a product
    holds for good.
    """
    rejected = set()
    for d in decisions:
        unchanged = d["fingerprint"] == fingerprint
        if d["decision"] == Decision.APPROVED:
            if unchanged:
                return d["asin"], d["amazon_title"], Decision.APPROVED, d["asin"]
        elif d["asin"] != _ANY_ASIN or unchanged:
            rejected.add(d["asin"])
    candidate = result.candidate
    asin = normalize_asin(candidate.asin) if candidate else None
    title = candidate.title if candidate else None
    exact = asin is not None and result.status is MatchStatus.EXACT
    if asin in rejected or (_ANY_ASIN in rejected and not exact):
        return asin, title, Decision.REJECTED, None
    return asin, title, Decision.NONE, asin if exact else None
