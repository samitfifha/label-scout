"""Turn :class:`LabelSignals` into a ranked list of 0-100 scores. Pure functions: no I/O.

Each component lies in [0, 1]; the score is ``100 * sum(weight * component)`` (weights are
normalised by the config loader), rounded to one decimal.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Sequence

from label_scout.config import UNKNOWN_REGION, ScoringConfig
from label_scout.models import LabelScore, LabelSignals

MIN_RELEASES_FOR_OPENNESS = 3
NEUTRAL = 0.5
RECENCY_OLD = 0.2


def filter_labels(signals: Iterable[LabelSignals], config: ScoringConfig) -> list[LabelSignals]:
    """Keep labels with enough fan overlap **or** enough scene releases, and tracked labels."""
    return [
        s
        for s in signals
        if s.tracked
        or s.fan_overlap >= config.min_fan_overlap
        or s.scene_releases >= config.min_scene_releases
    ]


def score_labels(
    signals: Iterable[LabelSignals],
    config: ScoringConfig,
    *,
    target_regions: Collection[str],
    current_year: int,
) -> list[LabelScore]:
    """Filter, score and sort labels (score desc, then fan overlap desc, then name).

    The fan-overlap maximum ignores labels the artist already released on: their supporters
    own them by construction (e.g. the seed release's own label), which would squash the
    scale for every other label. Their own component is capped at 1.
    """
    kept = filter_labels(signals, config)
    max_fans = max(
        (s.fan_overlap for s in kept if not s.already_released),
        default=max((s.fan_overlap for s in kept), default=0),
    )
    max_releases = max((s.scene_releases for s in kept), default=0)
    scores = []
    for s in kept:
        breakdown = {
            "fan_overlap": log_ratio(s.fan_overlap, max_fans),
            "scene_activity": log_ratio(s.scene_releases, max_releases),
            "openness": openness(s),
            "recency": recency(s.last_year, current_year),
            "region": region_fit(s.region, target_regions),
        }
        total = sum(config.weights[name] * value for name, value in breakdown.items())
        scores.append(LabelScore(signals=s, score=round(100 * total, 1), breakdown=breakdown))
    return sort_scores(scores)


def sort_scores(scores: Sequence[LabelScore]) -> list[LabelScore]:
    """Sort by score desc, then fan overlap desc, then display name."""
    return sorted(
        scores,
        key=lambda x: (-x.score, -x.signals.fan_overlap, x.signals.display_name.casefold()),
    )


def log_ratio(value: int, maximum: int) -> float:
    """``log1p(value) / log1p(maximum)`` capped at 1, or 0 when the maximum is 0.

    >>> log_ratio(0, 10), log_ratio(10, 10), log_ratio(20, 10)
    (0.0, 1.0, 1.0)
    """
    if maximum <= 0:
        return 0.0
    return min(1.0, math.log1p(value) / math.log1p(maximum))


def openness(signals: LabelSignals) -> float:
    """Share of distinct artists per release; neutral below 3 releases.

    Uses all known Discogs releases when present, else distinct Bandcamp items.
    """
    releases = signals.discogs_releases or signals.bandcamp_items
    if releases < MIN_RELEASES_FOR_OPENNESS:
        return NEUTRAL
    return min(1.0, signals.distinct_artists / releases)


def recency(last_year: int | None, current_year: int) -> float:
    """1 if released within the last year, 0.5 two years ago or unknown, 0.2 older.

    >>> [recency(y, 2026) for y in (2026, 2025, 2024, 2020, None)]
    [1.0, 1.0, 0.5, 0.2, 0.5]
    """
    if last_year is None:
        return NEUTRAL
    if last_year >= current_year - 1:
        return 1.0
    if last_year == current_year - 2:
        return NEUTRAL
    return RECENCY_OLD


def region_fit(region: str, target_regions: Collection[str]) -> float:
    """1 for a target region, 0.5 when unknown, 0 otherwise."""
    if region in target_regions:
        return 1.0
    if region == UNKNOWN_REGION:
        return NEUTRAL
    return 0.0
