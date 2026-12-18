from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from label_scout import storage
from label_scout.aggregate import group_by_label
from label_scout.config import load_config
from label_scout.history import record_snapshot, whats_new
from label_scout.models import DiscogsRelease, LabelScore, LabelSignals

CONFIG = load_config(Path(__file__).resolve().parents[1] / "config.yaml")


def score(key: str, value: float) -> LabelScore:
    signals = LabelSignals(
        key=key,
        display_name=key.title(),
        bandcamp_account=None,
        discogs_name=key.title(),
        fan_overlap=1,
        bandcamp_items=0,
        scene_releases=1,
        discogs_releases=1,
        distinct_artists=1,
        last_year=2026,
        country=None,
        region="unknown",
        already_released=False,
        sources=("discogs",),
    )
    return LabelScore(signals, value, {})


def release(rid: int, label: str, year: int = 2026, style: str = "Minimal") -> DiscogsRelease:
    return DiscogsRelease(rid, label, "Artist", f"Title {rid}", year, "Romania", (style,))


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = storage.connect(tmp_path / "db.sqlite")
    yield conn
    conn.close()


def test_first_run_is_only_a_baseline(connection: sqlite3.Connection) -> None:
    groups = group_by_label([], [release(1, "Alpha")], CONFIG)
    record_snapshot(connection, [score("alpha", 50)], groups, today=date(2026, 10, 19))
    assert whats_new(connection, groups, CONFIG).since is None


def test_entered_top_and_new_releases(connection: sqlite3.Connection) -> None:
    week1 = group_by_label([], [release(1, "Alpha"), release(2, "Beta")], CONFIG)
    record_snapshot(
        connection,
        [score("alpha", 60), score("beta", 50), score("gamma", 40)],
        week1,
        today=date(2026, 10, 19),
    )
    releases = [
        release(1, "Alpha"),
        release(2, "Beta"),
        release(3, "Gamma"),
        release(4, "Alpha"),
        release(5, "Alpha", style="Techno"),
    ]
    week2 = group_by_label([], releases, CONFIG)
    record_snapshot(
        connection,
        [score("gamma", 70), score("alpha", 60), score("beta", 50)],
        week2,
        today=date(2026, 10, 26),
    )
    new = whats_new(connection, week2, CONFIG, top=2)
    assert new.since == "2026-10-19"
    assert [(c.key, c.rank, c.previous_rank) for c in new.entered_top] == [("gamma", 1, 3)]
    assert sorted(r.release_id for r in new.new_releases) == [3, 4]  # 5 is not in the scene


def test_rerun_on_the_same_day_replaces_the_snapshot(connection: sqlite3.Connection) -> None:
    groups = group_by_label([], [], CONFIG)
    record_snapshot(connection, [score("alpha", 60)], groups, today=date(2026, 10, 19))
    record_snapshot(connection, [score("beta", 60)], groups, today=date(2026, 10, 19))
    keys = [row[0] for row in connection.execute("SELECT key FROM rank_history")]
    assert keys == ["beta"]


def test_read_only_database_without_history(tmp_path: Path) -> None:
    storage.connect(tmp_path / "db.sqlite").close()
    connection = storage.connect_read_only(tmp_path / "db.sqlite")
    assert whats_new(connection, group_by_label([], [], CONFIG), CONFIG).since is None
    connection.close()
