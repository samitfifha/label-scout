from __future__ import annotations

from pathlib import Path

import pytest

from label_scout import storage
from label_scout.config import load_config
from label_scout.models import BandcampFan, BandcampItem, DiscogsRelease, LabelScore, LabelSignals
from label_scout.ranking import RankingFilters, filter_scores, rank_labels

PROJECT_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def entry(name: str, score: float, **overrides: object) -> LabelScore:
    values: dict[str, object] = {
        "key": name.lower(),
        "display_name": name,
        "bandcamp_account": name.lower(),
        "discogs_name": None,
        "fan_overlap": 2,
        "bandcamp_items": 3,
        "scene_releases": 0,
        "discogs_releases": 0,
        "distinct_artists": 2,
        "last_year": None,
        "country": None,
        "region": "europe",
        "already_released": False,
        "sources": ("bandcamp",),
    }
    return LabelScore(LabelSignals(**(values | overrides)), score, {})  # type: ignore[arg-type]


SCORES = [
    entry("Welter", 70, sources=("bandcamp", "discogs")),
    entry("Organic", 60, already_released=True, region="unknown"),
    entry("Nervous", 55, region="other", sources=("discogs",), tracked=True),
    entry("Pirka", 40),
]


def names(scores: list[LabelScore]) -> list[str]:
    return [s.signals.display_name for s in scores]


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        (RankingFilters(), ["Welter", "Organic", "Nervous", "Pirka"]),
        (RankingFilters(regions={"europe"}), ["Welter", "Pirka"]),
        (RankingFilters(min_score=56), ["Welter", "Organic"]),
        (RankingFilters(source="discogs"), ["Welter", "Nervous"]),
        (RankingFilters(source="bandcamp"), ["Welter", "Organic", "Pirka"]),
        (RankingFilters(source="both"), ["Welter"]),
        (RankingFilters(hide_already_released=True), ["Welter", "Nervous", "Pirka"]),
        (RankingFilters(search="  PIR "), ["Pirka"]),
        (RankingFilters(tracked_only=True), ["Nervous"]),
        (RankingFilters(statuses={"sent"}), ["Welter"]),
        (RankingFilters(statuses={""}), ["Organic", "Nervous", "Pirka"]),
    ],
)
def test_filter_scores(filters: RankingFilters, expected: list[str]) -> None:
    assert names(filter_scores(SCORES, filters, {"welter": "sent"})) == expected


def test_rank_labels_and_last_update_from_database(tmp_path: Path) -> None:
    config = load_config(PROJECT_CONFIG)
    connection = storage.connect(tmp_path / "db.sqlite")
    assert storage.last_update(connection) is None
    for fan in ("f1", "f2"):
        storage.upsert_fan(
            connection, BandcampFan(fan, None, "seed", "ok"), fetched_at="2026-01-02"
        )
        storage.upsert_items(connection, [BandcampItem(fan, "https://lbl.bandcamp.com/a", "lbl")])
    release = DiscogsRelease(1, "LBL", "A", "T", 2025, "Romania", ("Minimal",))
    storage.upsert_releases(connection, [release], fetched_at="2026-03-04")
    [score] = rank_labels(connection, config, current_year=2026)
    assert score.signals.sources == ("bandcamp", "discogs")
    assert storage.last_update(connection) == "2026-03-04"
    assert storage.fans_per_seed(connection) == {"seed": 2}
    connection.close()
