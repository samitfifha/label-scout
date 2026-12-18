from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from label_scout import storage
from label_scout.models import (
    BandcampAccount,
    BandcampFan,
    BandcampItem,
    DiscogsLabel,
    DiscogsRelease,
)


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = storage.connect(tmp_path / "nested" / "db.sqlite")
    yield conn
    conn.close()


FAN = BandcampFan("pascal", 42, "https://organicsociety.bandcamp.com/album/x", "ok")


def test_connect_creates_schema(connection: sqlite3.Connection) -> None:
    assert storage.table_counts(connection) == {table: 0 for table in storage.TABLES}


def test_fan_upsert_is_idempotent(connection: sqlite3.Connection) -> None:
    storage.upsert_fan(connection, FAN, fetched_at="2026-01-01T00:00:00+00:00")
    storage.upsert_fan(connection, BandcampFan("pascal", 42, FAN.source_url, "private"))
    rows = connection.execute("SELECT status FROM bandcamp_fans").fetchall()
    assert [row["status"] for row in rows] == ["private"]


def test_items_upsert(connection: sqlite3.Connection) -> None:
    storage.upsert_fan(connection, FAN)
    item = BandcampItem("pascal", "https://lbl.bandcamp.com/album/a", "lbl", "Band", "A", "album")
    assert storage.upsert_items(connection, [item, item]) == 2
    assert storage.table_counts(connection)["bandcamp_items"] == 1


def test_items_require_known_fan(connection: sqlite3.Connection) -> None:
    item = BandcampItem("ghost", "https://lbl.bandcamp.com/album/a", "lbl")
    with pytest.raises(sqlite3.IntegrityError):
        storage.upsert_items(connection, [item])


def test_releases_upsert_deduplicates_and_stores_styles_as_json(
    connection: sqlite3.Connection,
) -> None:
    release = DiscogsRelease(1, "Label", "Artist", "Title", 2025, "Romania", ("Minimal",), "X01")
    updated = DiscogsRelease(1, "Label", "Artist", "Title", 2025, "Romania", ("Minimal", "House"))
    storage.upsert_releases(connection, [release])
    storage.upsert_releases(connection, [updated])
    row = connection.execute("SELECT styles, catno FROM discogs_releases").fetchone()
    assert json.loads(row["styles"]) == ["Minimal", "House"]
    assert row["catno"] is None
    assert storage.table_counts(connection)["discogs_releases"] == 1


def test_replace_fan_items_drops_stale_items(connection: sqlite3.Connection) -> None:
    storage.upsert_fan(connection, FAN)
    old = BandcampItem("pascal", "https://lbl.bandcamp.com/album/old", "lbl")
    new = BandcampItem("pascal", "https://lbl.bandcamp.com/album/new", "lbl")
    storage.upsert_items(connection, [old])
    assert storage.replace_fan_items(connection, "pascal", [new]) == 1
    urls = [row[0] for row in connection.execute("SELECT item_url FROM bandcamp_items")]
    assert urls == [new.item_url]


def test_load_round_trip(connection: sqlite3.Connection) -> None:
    storage.upsert_fan(connection, FAN)
    item = BandcampItem("pascal", "https://lbl.bandcamp.com/album/a", "lbl", "Band", "A", "album")
    release = DiscogsRelease(9, "Label", "Artist", "Title", 2025, None, ("Minimal", "House"), None)
    storage.upsert_items(connection, [item])
    storage.upsert_releases(connection, [release])
    assert storage.load_items(connection) == [item]
    assert storage.load_releases(connection) == [release]


def test_account_upsert_round_trip(connection: sqlite3.Connection) -> None:
    storage.upsert_account(connection, BandcampAccount("lbl", "Lbl", None, None))
    storage.upsert_account(connection, BandcampAccount("lbl", "Lbl", "Romania", "Lbl Records"))
    assert storage.load_accounts(connection) == [
        BandcampAccount("lbl", "Lbl", "Romania", "Lbl Records")
    ]


def test_connect_read_only_refuses_writes(tmp_path: Path) -> None:
    database = tmp_path / "db.sqlite"
    storage.connect(database).close()
    connection = storage.connect_read_only(database)
    assert storage.table_counts(connection)["bandcamp_fans"] == 0
    with pytest.raises(sqlite3.OperationalError):
        storage.upsert_fan(connection, FAN)
    connection.close()


def test_tracked_labels_from_a_database_without_the_table(tmp_path: Path) -> None:
    database = tmp_path / "old.sqlite"
    sqlite3.connect(database).close()  # an empty database, as created by an older version
    connection = storage.connect_read_only(database)
    assert storage.load_tracked_labels(connection) == []
    connection.close()


def test_discogs_label_pages_round_trip(connection: sqlite3.Connection) -> None:
    page = DiscogsLabel(7, "Welter Records", "demo@welter.ro", ("https://soundcloud.com/w",))
    storage.upsert_discogs_label(connection, page)
    storage.upsert_discogs_label(connection, page)
    assert storage.load_discogs_labels(connection) == [page]
