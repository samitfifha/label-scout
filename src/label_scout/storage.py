"""SQLite schema and repository functions. All writes are idempotent upserts."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from label_scout.models import (
    BandcampAccount,
    BandcampFan,
    BandcampItem,
    DiscogsLabel,
    DiscogsRelease,
    TrackedLabel,
)

TABLES: tuple[str, ...] = (
    "bandcamp_fans",
    "bandcamp_items",
    "bandcamp_accounts",
    "discogs_releases",
    "tracked_labels",
    "discogs_labels",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS bandcamp_fans (
    username      TEXT PRIMARY KEY,
    fan_id        INTEGER,
    source_url    TEXT NOT NULL,
    status        TEXT NOT NULL,
    fetched_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bandcamp_items (
    username      TEXT NOT NULL REFERENCES bandcamp_fans(username),
    item_url      TEXT NOT NULL,
    account       TEXT NOT NULL,
    band_name     TEXT,
    item_title    TEXT,
    item_type     TEXT,
    PRIMARY KEY (username, item_url)
);

CREATE TABLE IF NOT EXISTS bandcamp_accounts (
    account       TEXT PRIMARY KEY,
    name          TEXT,
    location      TEXT,
    discogs_label TEXT,
    fetched_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discogs_releases (
    release_id    INTEGER PRIMARY KEY,
    label         TEXT NOT NULL,
    artist        TEXT,
    title         TEXT,
    year          INTEGER,
    country       TEXT,
    styles        TEXT,
    catno         TEXT,
    fetched_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tracked_labels (
    url           TEXT PRIMARY KEY,
    kind          TEXT NOT NULL,
    account       TEXT,
    discogs_name  TEXT,
    status        TEXT NOT NULL,
    fetched_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discogs_labels (
    name          TEXT PRIMARY KEY,
    label_id      INTEGER NOT NULL,
    contact_info  TEXT,
    urls          TEXT,
    fetched_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_account ON bandcamp_items(account);
CREATE INDEX IF NOT EXISTS idx_releases_label ON discogs_releases(label);
"""


def utc_now_iso() -> str:
    """Return the current UTC time as an ISO 8601 string (seconds precision)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(database: Path) -> sqlite3.Connection:
    """Open (creating if needed) the database and make sure the schema exists."""
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA)
    return connection


def connect_read_only(database: Path) -> sqlite3.Connection:
    """Open an existing database without write access (for the dashboard)."""
    connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def upsert_fan(
    connection: sqlite3.Connection, fan: BandcampFan, fetched_at: str | None = None
) -> None:
    """Insert or update one Bandcamp fan."""
    with connection:
        connection.execute(
            """
            INSERT INTO bandcamp_fans (username, fan_id, source_url, status, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                fan_id = excluded.fan_id,
                source_url = excluded.source_url,
                status = excluded.status,
                fetched_at = excluded.fetched_at
            """,
            (fan.username, fan.fan_id, fan.source_url, fan.status, fetched_at or utc_now_iso()),
        )


_UPSERT_ITEM_SQL = """
    INSERT INTO bandcamp_items (username, item_url, account, band_name, item_title, item_type)
    VALUES (?, ?, ?, ?, ?, ?)
    ON CONFLICT(username, item_url) DO UPDATE SET
        account = excluded.account,
        band_name = excluded.band_name,
        item_title = excluded.item_title,
        item_type = excluded.item_type
"""


def _item_rows(items: Iterable[BandcampItem]) -> list[tuple[str | None, ...]]:
    return [
        (i.username, i.item_url, i.account, i.band_name, i.item_title, i.item_type) for i in items
    ]


def upsert_items(connection: sqlite3.Connection, items: Iterable[BandcampItem]) -> int:
    """Insert or update collection items; return how many rows were written."""
    rows = _item_rows(items)
    with connection:
        connection.executemany(_UPSERT_ITEM_SQL, rows)
    return len(rows)


def replace_fan_items(
    connection: sqlite3.Connection, username: str, items: Iterable[BandcampItem]
) -> int:
    """Atomically replace a fan's collection snapshot; return how many items were written."""
    rows = _item_rows(items)
    with connection:
        connection.execute("DELETE FROM bandcamp_items WHERE username = ?", (username,))
        connection.executemany(_UPSERT_ITEM_SQL, rows)
    return len(rows)


def upsert_releases(
    connection: sqlite3.Connection,
    releases: Iterable[DiscogsRelease],
    fetched_at: str | None = None,
) -> int:
    """Insert or update Discogs releases; return how many rows were written."""
    timestamp = fetched_at or utc_now_iso()
    rows = [
        (
            r.release_id,
            r.label,
            r.artist,
            r.title,
            r.year,
            r.country,
            json.dumps(list(r.styles)),
            r.catno,
            timestamp,
        )
        for r in releases
    ]
    with connection:
        connection.executemany(
            """
            INSERT INTO discogs_releases
                (release_id, label, artist, title, year, country, styles, catno, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(release_id) DO UPDATE SET
                label = excluded.label,
                artist = excluded.artist,
                title = excluded.title,
                year = excluded.year,
                country = excluded.country,
                styles = excluded.styles,
                catno = excluded.catno,
                fetched_at = excluded.fetched_at
            """,
            rows,
        )
    return len(rows)


def table_counts(connection: sqlite3.Connection) -> dict[str, int]:
    """Return the number of rows in each table."""
    return {
        table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in TABLES
    }


def load_items(connection: sqlite3.Connection) -> list[BandcampItem]:
    """Return every stored Bandcamp collection item."""
    rows = connection.execute(
        "SELECT username, item_url, account, band_name, item_title, item_type FROM bandcamp_items"
    )
    return [BandcampItem(*row) for row in rows]


def load_releases(connection: sqlite3.Connection) -> list[DiscogsRelease]:
    """Return every stored Discogs release."""
    rows = connection.execute(
        "SELECT release_id, label, artist, title, year, country, styles, catno"
        " FROM discogs_releases"
    )
    return [
        DiscogsRelease(
            release_id=row["release_id"],
            label=row["label"],
            artist=row["artist"],
            title=row["title"],
            year=row["year"],
            country=row["country"],
            styles=tuple(json.loads(row["styles"] or "[]")),
            catno=row["catno"],
        )
        for row in rows
    ]


def upsert_account(
    connection: sqlite3.Connection, account: BandcampAccount, fetched_at: str | None = None
) -> None:
    """Insert or update one enriched Bandcamp account profile."""
    with connection:
        connection.execute(
            """
            INSERT INTO bandcamp_accounts (account, name, location, discogs_label, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(account) DO UPDATE SET
                name = excluded.name,
                location = excluded.location,
                discogs_label = excluded.discogs_label,
                fetched_at = excluded.fetched_at
            """,
            (
                account.account,
                account.name,
                account.location,
                account.discogs_label,
                fetched_at or utc_now_iso(),
            ),
        )


def load_accounts(connection: sqlite3.Connection) -> list[BandcampAccount]:
    """Return every enriched Bandcamp account profile."""
    rows = connection.execute(
        "SELECT account, name, location, discogs_label FROM bandcamp_accounts"
    )
    return [BandcampAccount(*row) for row in rows]


def enrichment_candidates(connection: sqlite3.Connection, min_fans: int) -> list[tuple[str, str]]:
    """Return ``(account, sample item_url)`` for accounts owned by at least ``min_fans`` fans.

    The sample URL is on ``*.bandcamp.com`` whenever the account has one.
    """
    rows = connection.execute(
        """
        SELECT account,
               COALESCE(MIN(CASE WHEN item_url LIKE 'https://%.bandcamp.com/%' THEN item_url END),
                        MIN(item_url))
        FROM bandcamp_items
        GROUP BY account
        HAVING COUNT(DISTINCT username) >= ?
        ORDER BY COUNT(DISTINCT username) DESC, account
        """,
        (min_fans,),
    )
    return [(account, url) for account, url in rows]


def last_update(connection: sqlite3.Connection) -> str | None:
    """Most recent ``fetched_at`` across tables (ISO 8601 UTC), or ``None`` when empty."""
    row = connection.execute(
        """
        SELECT MAX(fetched_at) FROM (
            SELECT fetched_at FROM bandcamp_fans
            UNION ALL SELECT fetched_at FROM bandcamp_accounts
            UNION ALL SELECT fetched_at FROM discogs_releases
        )
        """
    ).fetchone()
    return row[0]


def replace_tracked_labels(
    connection: sqlite3.Connection, labels: Iterable[TrackedLabel], fetched_at: str | None = None
) -> int:
    """Replace the resolved tracked labels (labels removed in the dashboard disappear)."""
    timestamp = fetched_at or utc_now_iso()
    rows = [(t.url, t.kind, t.account, t.discogs_name, t.status, timestamp) for t in labels]
    with connection:
        connection.execute("DELETE FROM tracked_labels")
        connection.executemany(
            "INSERT INTO tracked_labels (url, kind, account, discogs_name, status, fetched_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
    return len(rows)


def load_tracked_labels(connection: sqlite3.Connection) -> list[TrackedLabel]:
    """Return the resolved tracked labels (none in a database created before this table)."""
    if not has_table(connection, "tracked_labels"):
        return []
    rows = connection.execute(
        "SELECT url, kind, account, discogs_name, status FROM tracked_labels ORDER BY url"
    )
    return [TrackedLabel(*row) for row in rows]


def has_table(connection: sqlite3.Connection, table: str) -> bool:
    """True when ``table`` exists (read-only connections cannot create missing tables)."""
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def fans_per_seed(connection: sqlite3.Connection) -> dict[str, int]:
    """Number of fans collected from each seed release (``source_url``)."""
    rows = connection.execute(
        "SELECT source_url, COUNT(*) FROM bandcamp_fans WHERE status = 'ok' GROUP BY source_url"
    )
    return dict(rows.fetchall())


def upsert_discogs_label(
    connection: sqlite3.Connection, label: DiscogsLabel, fetched_at: str | None = None
) -> None:
    """Insert or update a Discogs label page (contact, links)."""
    with connection:
        connection.execute(
            """
            INSERT INTO discogs_labels (name, label_id, contact_info, urls, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                label_id = excluded.label_id,
                contact_info = excluded.contact_info,
                urls = excluded.urls,
                fetched_at = excluded.fetched_at
            """,
            (
                label.name,
                label.label_id,
                label.contact_info,
                json.dumps(list(label.urls)),
                fetched_at or utc_now_iso(),
            ),
        )


def load_discogs_labels(connection: sqlite3.Connection) -> list[DiscogsLabel]:
    """Return the stored Discogs label pages (none in an older database)."""
    if not has_table(connection, "discogs_labels"):
        return []
    rows = connection.execute("SELECT label_id, name, contact_info, urls FROM discogs_labels")
    return [
        DiscogsLabel(
            label_id=row["label_id"],
            name=row["name"],
            contact_info=row["contact_info"],
            urls=tuple(json.loads(row["urls"] or "[]")),
        )
        for row in rows
    ]
