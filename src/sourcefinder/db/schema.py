"""Database schema and migrations."""

from __future__ import annotations

import sqlite3

#: One script per version. Append only: a released script is never edited.
MIGRATIONS = [
    """
    CREATE TABLE scans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL,
        demo INTEGER NOT NULL,
        mode TEXT NOT NULL,
        input_text TEXT NOT NULL,
        seller_ref TEXT,
        label TEXT NOT NULL,
        state TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        issue TEXT,
        discovery_done INTEGER NOT NULL DEFAULT 0,
        coverage_complete INTEGER,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );

    CREATE TABLE partitions (
        scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        status TEXT NOT NULL,
        expected INTEGER,
        retrieved INTEGER NOT NULL,
        cursor TEXT,
        parent TEXT,
        detail TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (scan_id, key)
    );

    CREATE TABLE listings (
        id INTEGER PRIMARY KEY,
        scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
        listing_id TEXT NOT NULL,
        title TEXT NOT NULL,
        url TEXT NOT NULL,
        payload TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        done INTEGER NOT NULL DEFAULT 0,
        expires_at REAL,
        UNIQUE (scan_id, listing_id)
    );
    CREATE INDEX listings_pending ON listings (scan_id, id) WHERE done = 0;
    CREATE INDEX listings_expiry ON listings (expires_at) WHERE expires_at IS NOT NULL;

    CREATE TABLE matches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        listing_row INTEGER NOT NULL UNIQUE REFERENCES listings(id) ON DELETE CASCADE,
        scan_id INTEGER NOT NULL,
        listing_id TEXT NOT NULL,
        status TEXT NOT NULL,
        confidence REAL NOT NULL,
        asin TEXT,
        amazon_title TEXT,
        result TEXT NOT NULL,
        error TEXT,
        searched INTEGER NOT NULL,
        decision TEXT NOT NULL,
        link_asin TEXT,
        matcher_version TEXT NOT NULL,
        matched_at REAL NOT NULL
    );
    CREATE INDEX matches_scan ON matches (scan_id, id);
    CREATE INDEX matches_status ON matches (scan_id, status, decision, searched, id);
    CREATE INDEX matches_link ON matches (scan_id, link_asin) WHERE link_asin IS NOT NULL;
    CREATE INDEX matches_listing ON matches (listing_id);

    CREATE TABLE candidates (
        provider TEXT NOT NULL,
        asin TEXT NOT NULL,
        payload TEXT NOT NULL,
        expires_at REAL NOT NULL,
        PRIMARY KEY (provider, asin)
    ) WITHOUT ROWID;
    CREATE INDEX candidates_expiry ON candidates (expires_at);

    CREATE TABLE lookups (
        provider TEXT NOT NULL,
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        asins TEXT NOT NULL,
        expires_at REAL NOT NULL,
        PRIMARY KEY (provider, kind, key)
    ) WITHOUT ROWID;
    CREATE INDEX lookups_expiry ON lookups (expires_at);

    CREATE TABLE decisions (
        listing_id TEXT NOT NULL,
        asin TEXT NOT NULL,
        decision TEXT NOT NULL,
        amazon_title TEXT,
        fingerprint TEXT NOT NULL,
        decided_at REAL NOT NULL,
        PRIMARY KEY (listing_id, asin)
    ) WITHOUT ROWID;

    CREATE TABLE exported_asins (
        asin TEXT PRIMARY KEY,
        first_exported_at REAL NOT NULL,
        last_exported_at REAL NOT NULL
    ) WITHOUT ROWID;

    CREATE TABLE provider_usage (
        day TEXT NOT NULL,
        provider TEXT NOT NULL,
        scan_id INTEGER NOT NULL,
        requests INTEGER NOT NULL,
        tokens INTEGER NOT NULL,
        PRIMARY KEY (day, provider, scan_id)
    ) WITHOUT ROWID;
    """,
    # Stores that were queued together belong to one queue, named after its first scan.
    """
    ALTER TABLE scans ADD COLUMN queue_id INTEGER;
    UPDATE scans SET queue_id = id;
    """,
    # Scanning a store again: what is known already, and what was exported before.
    """
    ALTER TABLE scans ADD COLUMN full_scan INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE listings ADD COLUMN known INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE listings ADD COLUMN due INTEGER NOT NULL DEFAULT 0;
    DROP INDEX listings_pending;
    CREATE INDEX listings_pending ON listings (scan_id, due, id) WHERE done = 0;
    ALTER TABLE matches ADD COLUMN reused INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX matches_reused ON matches (scan_id) WHERE reused;
    ALTER TABLE lookups ADD COLUMN stored_at REAL NOT NULL DEFAULT 0;
    ALTER TABLE exported_asins ADD COLUMN scan_id INTEGER;
    """,
    # Every search answer is kept as it was given. Products used to be shared between answers,
    # so what a product was judged by depended on which search had returned it last.
    """
    DROP TABLE lookups;
    DROP TABLE candidates;
    CREATE TABLE answers (
        provider TEXT NOT NULL,
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        candidates BLOB NOT NULL,
        stored_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        PRIMARY KEY (provider, kind, key)
    );
    CREATE INDEX answers_expiry ON answers (expires_at);
    """,
    # Amazon.de products behind Google's own links used to be overlooked. Products that were
    # not found therefore count as not searched yet.
    """
    DELETE FROM answers WHERE provider = 'google_lens';
    UPDATE matches SET searched = 0
        WHERE status = 'not_found' AND decision = 'none'
        AND scan_id IN (SELECT id FROM scans WHERE demo = 0);
    """,
    # Every product from the result pages that were loaded, to find it again by its title without
    # another page. ``product_terms`` tells how many titles contain a word.
    """
    CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY,
        provider TEXT NOT NULL,
        asin TEXT NOT NULL,
        title TEXT NOT NULL,
        picture TEXT NOT NULL,
        choice TEXT NOT NULL,  -- what the buyer can choose, such as the size
        seen_at REAL NOT NULL,
        UNIQUE (provider, asin)
    );
    CREATE INDEX IF NOT EXISTS products_seen ON products (seen_at);
    CREATE VIRTUAL TABLE IF NOT EXISTS product_words USING fts5(
        title, content='products', content_rowid='id', detail=none,
        tokenize='unicode61 remove_diacritics 2'
    );
    CREATE VIRTUAL TABLE IF NOT EXISTS product_terms USING fts5vocab('product_words', 'row');
    """,
]


def migrate(db: sqlite3.Connection) -> None:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError(
            "This database was written by a newer version of SourceFinder. Please update the app."
        )
    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        db.executescript(f"BEGIN IMMEDIATE; {script}; PRAGMA user_version = {number}; COMMIT;")
