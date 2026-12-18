from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from label_scout import storage
from label_scout.aggregate import aggregate
from label_scout.collectors import discogs, tracked
from label_scout.config import Config, load_config
from label_scout.http_client import HttpResponse, NetworkError
from label_scout.models import BandcampItem, DiscogsRelease, TrackedLabel
from label_scout.scoring import filter_labels

FIXTURES = Path(__file__).parent / "fixtures"
PROJECT_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
BANDCAMP_URL = "https://welterrecords.bandcamp.com/music"
DISCOGS_URL = "https://www.discogs.com/label/1232548"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def ok(text: str) -> HttpResponse:
    return HttpResponse("", 200, text)


class FakeClient:
    """Bandcamp pages by URL, Discogs label lookups by URL, Discogs searches by type."""

    def __init__(self, pages: dict[str, HttpResponse | Exception]) -> None:
        self.pages = pages

    def get(
        self, url: str, *, params: dict[str, Any] | None = None, headers: Any = None
    ) -> HttpResponse:
        key = f"search:{params['type']}" if url == discogs.SEARCH_URL and params else url
        outcome = self.pages.get(key, HttpResponse(url, 404, ""))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


PAGES: dict[str, HttpResponse | Exception] = {
    BANDCAMP_URL: ok(fixture_text("bandcamp_label_music.html")),
    discogs.LABEL_URL.format(label_id=1232548): ok(fixture_text("discogs_label.json")),
    "search:label": ok(fixture_text("discogs_label_search.json")),
    "search:release": ok(fixture_text("discogs_label_releases.json")),
}


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = storage.connect(tmp_path / "db.sqlite")
    yield conn
    conn.close()


def config_with(*urls: str) -> Config:
    return replace(load_config(PROJECT_CONFIG), tracked_labels=urls)


@pytest.mark.parametrize("url", [BANDCAMP_URL, DISCOGS_URL])
def test_tracked_label_is_resolved_and_stored(url: str, connection: sqlite3.Connection) -> None:
    run = tracked.collect(FakeClient(PAGES), connection, config_with(url), token=None)  # type: ignore[arg-type]
    assert (run.labels, run.resolved, run.discogs_matches, run.releases) == (1, 1, 1, 88)
    [label] = storage.load_tracked_labels(connection)
    assert label.discogs_name == "Welter Records" and label.status == "ok"
    assert storage.table_counts(connection)["discogs_releases"] == 88


def test_bandcamp_tracked_label_stores_its_profile(connection: sqlite3.Connection) -> None:
    tracked.collect(FakeClient(PAGES), connection, config_with(BANDCAMP_URL), token=None)  # type: ignore[arg-type]
    [profile] = storage.load_accounts(connection)
    assert (profile.name, profile.location) == ("Welter Records", "Romania")


def test_failures_are_recorded_not_raised(connection: sqlite3.Connection) -> None:
    pages = dict(PAGES) | {discogs.LABEL_URL.format(label_id=1232548): NetworkError("down")}
    config = config_with(DISCOGS_URL, "https://example.com/not-a-label")
    run = tracked.collect(FakeClient(pages), connection, config, token=None)  # type: ignore[arg-type]
    assert (run.labels, run.resolved) == (2, 0)
    assert {label.status for label in storage.load_tracked_labels(connection)} == {"error"}


def test_removed_labels_disappear(connection: sqlite3.Connection) -> None:
    tracked.collect(FakeClient(PAGES), connection, config_with(DISCOGS_URL), token=None)  # type: ignore[arg-type]
    tracked.collect(FakeClient(PAGES), connection, config_with(), token=None)  # type: ignore[arg-type]
    assert storage.load_tracked_labels(connection) == []


# --- aggregation and filtering -------------------------------------------------------------


def test_tracked_label_without_any_data_is_still_ranked() -> None:
    config = load_config(PROJECT_CONFIG)
    label = TrackedLabel(BANDCAMP_URL, "bandcamp", account="newlabel")
    [signals] = aggregate([], [], config, tracked=[label])
    assert signals.tracked and signals.bandcamp_account == "newlabel"
    assert signals.display_name == "newlabel"
    assert filter_labels([signals], config.scoring) == [signals]


def test_tracked_flag_lands_on_the_merged_label() -> None:
    config = load_config(PROJECT_CONFIG)
    items = [BandcampItem("f1", "https://welterrecords.bandcamp.com/album/a", "welterrecords")]
    releases = [DiscogsRelease(1, "Welter Records", "A", "T", 2025, "Romania", ("Minimal",))]
    label = TrackedLabel(DISCOGS_URL, "discogs", discogs_name="Welter Records")
    signals = aggregate(items, releases, config, tracked=[label])
    assert [(s.key, s.tracked, s.sources) for s in signals] == [
        ("welter", True, ("bandcamp", "discogs"))
    ]


def test_failed_tracked_labels_are_ignored() -> None:
    config = load_config(PROJECT_CONFIG)
    label = TrackedLabel(DISCOGS_URL, "", status="error")
    assert aggregate([], [], config, tracked=[label]) == []
