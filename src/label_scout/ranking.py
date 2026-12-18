"""Build the label ranking from the database (shared by the CLI and the dashboard)."""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from label_scout import storage
from label_scout.aggregate import LabelGroups, group_by_label, signals_from_groups
from label_scout.config import Config
from label_scout.models import LabelScore
from label_scout.scoring import score_labels


def load_groups(connection: sqlite3.Connection, config: Config) -> LabelGroups:
    """Read the stored raw data and group it by label key."""
    return group_by_label(
        storage.load_items(connection),
        storage.load_releases(connection),
        config,
        storage.load_accounts(connection),
        storage.load_tracked_labels(connection),
        storage.load_discogs_labels(connection),
    )


def rank_groups(groups: LabelGroups, config: Config, *, current_year: int) -> list[LabelScore]:
    """Score and sort already-grouped data."""
    return score_labels(
        signals_from_groups(groups, config),
        config.scoring,
        target_regions=config.regions.target,
        current_year=current_year,
    )


def rank_labels(
    connection: sqlite3.Connection, config: Config, *, current_year: int
) -> list[LabelScore]:
    """Aggregate stored raw data and return the scored, sorted labels. No network access."""
    return rank_groups(load_groups(connection, config), config, current_year=current_year)


SOURCE_FILTERS = ("any", "bandcamp", "discogs", "both")


@dataclass(frozen=True)
class RankingFilters:
    """Filters applied to the ranking in the dashboard."""

    regions: Collection[str] = ()  # empty: every region
    min_score: float = 0.0
    source: str = "any"  # any | bandcamp | discogs | both
    hide_already_released: bool = False
    search: str = ""
    tracked_only: bool = False
    statuses: Collection[str] = ()  # tracking statuses to keep ("" = not tracked yet); empty: all


def filter_scores(
    scores: Iterable[LabelScore],
    filters: RankingFilters,
    statuses: Mapping[str, str] | None = None,
) -> list[LabelScore]:
    """Keep the scores matching every filter, preserving their order.

    ``statuses`` maps label keys to their tracking status (absent: no status).
    """
    status_of = statuses or {}
    needle = filters.search.strip().casefold()
    kept = []
    for entry in scores:
        s = entry.signals
        if filters.regions and s.region not in filters.regions:
            continue
        if entry.score < filters.min_score:
            continue
        if not _matches_source(s.sources, filters.source):
            continue
        if filters.hide_already_released and s.already_released:
            continue
        if filters.tracked_only and not s.tracked:
            continue
        if filters.statuses and status_of.get(s.key, "") not in filters.statuses:
            continue
        haystack = " ".join(filter(None, (s.display_name, s.key, s.bandcamp_account))).casefold()
        if needle and needle not in haystack:
            continue
        kept.append(entry)
    return kept


def _matches_source(sources: Collection[str], wanted: str) -> bool:
    if wanted == "both":
        return {"bandcamp", "discogs"} <= set(sources)
    return wanted == "any" or wanted in sources
