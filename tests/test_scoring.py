from __future__ import annotations

import doctest
import math
from types import MappingProxyType

import pytest

from label_scout import scoring
from label_scout.config import WEIGHT_KEYS, ScoringConfig
from label_scout.models import LabelSignals
from label_scout.scoring import log_ratio, openness, recency, region_fit, score_labels

TARGETS = ("europe", "mena")
YEAR = 2026


def signals(name: str = "Lbl", **overrides: object) -> LabelSignals:
    values: dict[str, object] = {
        "key": name.lower(),
        "display_name": name,
        "bandcamp_account": None,
        "discogs_name": name,
        "fan_overlap": 2,
        "bandcamp_items": 0,
        "scene_releases": 10,
        "discogs_releases": 10,
        "distinct_artists": 5,
        "last_year": YEAR,
        "country": "Romania",
        "region": "europe",
        "already_released": False,
        "sources": ("discogs",),
    }
    return LabelSignals(**(values | overrides))  # type: ignore[arg-type]


def scoring_config(min_fans: int = 2, min_releases: int = 3, **weights: float) -> ScoringConfig:
    raw = {key: weights.get(key, 0.0) for key in WEIGHT_KEYS}
    total = sum(raw.values()) or 1.0
    return ScoringConfig(
        weights=MappingProxyType({k: v / total for k, v in raw.items()}),
        min_fan_overlap=min_fans,
        min_scene_releases=min_releases,
    )


EQUAL = scoring_config(**dict.fromkeys(WEIGHT_KEYS, 1.0))


def rank(labels: list[LabelSignals], config: ScoringConfig = EQUAL) -> list[scoring.LabelScore]:
    return score_labels(labels, config, target_regions=TARGETS, current_year=YEAR)


# --- components ----------------------------------------------------------------------------


def test_log_ratio() -> None:
    assert log_ratio(3, 7) == pytest.approx(math.log(4) / math.log(8))
    assert log_ratio(5, 0) == 0.0


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"discogs_releases": 10, "distinct_artists": 5}, 0.5),
        ({"discogs_releases": 2, "distinct_artists": 2}, 0.5),  # fewer than 3 releases: neutral
        ({"discogs_releases": 0, "bandcamp_items": 4, "distinct_artists": 1}, 0.25),  # fallback
        ({"discogs_releases": 3, "distinct_artists": 9}, 1.0),  # capped
        ({"scene_releases": 0, "discogs_releases": 20, "distinct_artists": 5}, 0.25),  # all
    ],
)
def test_openness(overrides: dict[str, int], expected: float) -> None:
    assert openness(signals(**overrides)) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("last_year", "current_year", "expected"),
    [(2026, 2026, 1.0), (2025, 2026, 1.0), (2024, 2026, 0.5), (2023, 2026, 0.2), (None, 2026, 0.5)],
)
def test_recency(last_year: int | None, current_year: int, expected: float) -> None:
    assert recency(last_year, current_year) == expected


@pytest.mark.parametrize(
    ("region", "expected"), [("europe", 1.0), ("mena", 1.0), ("unknown", 0.5), ("other", 0.0)]
)
def test_region_fit(region: str, expected: float) -> None:
    assert region_fit(region, TARGETS) == expected


def test_doctests() -> None:
    result = doctest.testmod(scoring)
    assert result.attempted > 0 and result.failed == 0


# --- filtering, normalisation, weights, ordering -------------------------------------------


def test_filter_keeps_fan_overlap_or_scene_releases() -> None:
    labels = [
        signals("Fans", fan_overlap=2, scene_releases=0),
        signals("Scene", fan_overlap=0, scene_releases=3),
        signals("Neither", fan_overlap=1, scene_releases=2),
    ]
    assert [s.display_name for s in scoring.filter_labels(labels, EQUAL)] == ["Fans", "Scene"]


def test_maxima_are_computed_over_filtered_labels() -> None:
    labels = [
        signals("A", fan_overlap=4, scene_releases=0),
        signals("Dropped", fan_overlap=1, scene_releases=2),
    ]
    only_fans = scoring_config(fan_overlap=1)
    [a] = rank(labels, only_fans)
    assert a.breakdown["fan_overlap"] == 1.0
    assert a.breakdown["scene_activity"] == 0.0  # max scene releases is 0 after filtering


def test_already_released_labels_do_not_set_the_fan_maximum() -> None:
    labels = [
        signals("Seed", fan_overlap=19, already_released=True),
        signals("Other", fan_overlap=6),
    ]
    by_name = {s.signals.display_name: s for s in rank(labels, scoring_config(fan_overlap=1))}
    assert by_name["Other"].breakdown["fan_overlap"] == 1.0
    assert by_name["Seed"].breakdown["fan_overlap"] == 1.0  # capped


def test_score_applies_normalised_weights() -> None:
    label = signals(region="other", last_year=2020)  # region 0, recency 0.2
    config = scoring_config(fan_overlap=3, recency=1)  # -> 0.75 / 0.25 after normalisation
    [result] = rank([label], config)
    assert result.breakdown["fan_overlap"] == 1.0
    assert result.score == pytest.approx(round(100 * (0.75 * 1.0 + 0.25 * 0.2), 1))
    assert set(result.breakdown) == set(WEIGHT_KEYS)


def test_scores_are_between_0_and_100_with_one_decimal() -> None:
    labels = [signals(f"L{i}", fan_overlap=i, scene_releases=i * 3) for i in range(2, 8)]
    for result in rank(labels):
        assert 0 <= result.score <= 100
        assert result.score == round(result.score, 1)
        assert all(0.0 <= v <= 1.0 for v in result.breakdown.values())


def test_current_year_is_injectable() -> None:
    label = signals(last_year=2024)
    config = scoring_config(recency=1)
    now = score_labels([label], config, target_regions=TARGETS, current_year=2025)
    later = score_labels([label], config, target_regions=TARGETS, current_year=2027)
    assert (now[0].score, later[0].score) == (100.0, 20.0)


def test_sort_by_score_then_fans_then_name() -> None:
    config = scoring_config(region=1)
    labels = [
        signals("beta", fan_overlap=2),
        signals("Alpha", fan_overlap=2),
        signals("Many fans", fan_overlap=5),
        signals("Low", region="other"),
    ]
    order = [s.signals.display_name for s in rank(labels, config)]
    assert order == ["Many fans", "Alpha", "beta", "Low"]


def test_empty_input() -> None:
    assert rank([]) == []


def test_score_keeps_the_original_signals() -> None:
    label = signals()
    [result] = rank([label])
    assert result.signals is label
