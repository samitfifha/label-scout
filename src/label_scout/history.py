"""What changed since the previous update: labels new in the top, new releases on top labels.

Each ``score`` saves a snapshot of the ranking (``rank_history``) and the date each Discogs
release was first seen (``release_seen``). "What's new" compares the latest snapshot with the
one before it, so the CLI digest and the dashboard show the same thing. The first run only
sets the baseline: nothing is reported as new.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from label_scout import storage
from label_scout.aggregate import LabelGroups, is_scene_release
from label_scout.config import Config
from label_scout.models import LabelScore
from label_scout.normalize import clean_label_name

TOP = 20
SNAPSHOT_SIZE = 100

SCHEMA = """
CREATE TABLE IF NOT EXISTS rank_history (
    snapshot  TEXT NOT NULL,
    key       TEXT NOT NULL,
    name      TEXT NOT NULL,
    rank      INTEGER NOT NULL,
    score     REAL NOT NULL,
    PRIMARY KEY (snapshot, key)
);

CREATE TABLE IF NOT EXISTS release_seen (
    release_id  INTEGER PRIMARY KEY,
    first_seen  TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class RankChange:
    """A label that entered the top since the previous snapshot."""

    name: str
    key: str
    rank: int
    previous_rank: int | None  # None: not ranked before


@dataclass(frozen=True)
class NewRelease:
    """A scene release first seen since the previous snapshot, on a top label."""

    label: str
    title: str  # "Artist - Title"
    year: int | None
    release_id: int


@dataclass(frozen=True)
class WhatsNew:
    since: str | None  # date of the previous snapshot (None: no previous update)
    entered_top: tuple[RankChange, ...] = ()
    new_releases: tuple[NewRelease, ...] = ()


def record_snapshot(
    connection: sqlite3.Connection,
    scores: Sequence[LabelScore],
    groups: LabelGroups,
    *,
    today: date,
) -> None:
    """Save today's ranking and mark every known release as seen (first run: baseline)."""
    connection.executescript(SCHEMA)
    snapshot = today.isoformat()
    rows = [
        (snapshot, s.signals.key, s.signals.display_name, rank, s.score)
        for rank, s in enumerate(scores[:SNAPSHOT_SIZE], start=1)
    ]
    release_ids = [
        (r.release_id, snapshot) for releases in groups.discogs.values() for r in releases
    ]
    with connection:
        connection.execute("DELETE FROM rank_history WHERE snapshot = ?", (snapshot,))
        connection.executemany(
            "INSERT INTO rank_history (snapshot, key, name, rank, score) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        connection.executemany(
            "INSERT OR IGNORE INTO release_seen (release_id, first_seen) VALUES (?, ?)",
            release_ids,
        )


def whats_new(
    connection: sqlite3.Connection, groups: LabelGroups, config: Config, *, top: int = TOP
) -> WhatsNew:
    """Compare the latest snapshot with the previous one (read-only)."""
    if not storage.has_table(connection, "rank_history"):
        return WhatsNew(since=None)
    snapshots = [
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT snapshot FROM rank_history ORDER BY snapshot DESC LIMIT 2"
        )
    ]
    if len(snapshots) < 2:
        return WhatsNew(since=None)
    latest, previous = snapshots
    current = _ranks(connection, latest)
    before = _ranks(connection, previous)
    entered = tuple(
        RankChange(name, key, rank, before.get(key, (None, None))[1])
        for key, (name, rank) in sorted(current.items(), key=lambda kv: kv[1][1])
        if rank <= top and (key not in before or before[key][1] > top)
    )
    seen_after = {
        row[0]
        for row in connection.execute(
            "SELECT release_id FROM release_seen WHERE first_seen > ?", (previous,)
        )
    }
    top_keys = {key: name for key, (name, rank) in current.items() if rank <= top}
    releases = tuple(
        NewRelease(
            label=top_keys[key],
            title=" - ".join(p for p in (clean_label_name(r.artist or ""), r.title) if p),
            year=r.year,
            release_id=r.release_id,
        )
        for key in top_keys
        for r in groups.discogs.get(key, [])
        if r.release_id in seen_after and is_scene_release(r, config.discogs)
    )
    return WhatsNew(since=previous, entered_top=entered, new_releases=releases)


def _ranks(connection: sqlite3.Connection, snapshot: str) -> dict[str, tuple[str, int]]:
    rows = connection.execute(
        "SELECT key, name, rank FROM rank_history WHERE snapshot = ?", (snapshot,)
    )
    return {key: (name, rank) for key, name, rank in rows}
