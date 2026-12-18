from __future__ import annotations

import doctest
from dataclasses import replace
from datetime import date
from pathlib import Path

from label_scout import booking_scores
from label_scout.aggregate import group_by_label, signals_from_groups
from label_scout.booking_scores import (
    PROMOTER,
    VENUE,
    build_entities,
    rank_bookings,
    suggest_artists,
)
from label_scout.bookings import Event, make_event
from label_scout.config import load_config
from label_scout.models import DiscogsRelease
from label_scout.scoring import score_labels

CONFIG = load_config(Path(__file__).resolve().parents[1] / "config.yaml")
TODAY = date(2026, 10, 25)
REFERENCES = frozenset({"raresh", "rhadoo", "petreinspirescu"})


def event(
    day: str,
    venue: str,
    promoter: str,
    lineup: str,
    city: str = "Bucharest",
    country: str = "Romania",
) -> Event:
    return make_event(
        {
            "date": day,
            "venue": venue,
            "promoter": promoter,
            "lineup": lineup,
            "city": city,
            "country": country,
        }
    )


EVENTS = [
    event("2026-05-30", "Club Guesthouse", "Sunwaves", "Raresh; Rhadoo; Local DJ"),
    event("2026-08-01", "Club Guesthouse", "Sunwaves", "Petre Inspirescu"),
    event("2025-02-01", "Fabric", "Fabric", "Raresh", city="London", country="UK"),
    event("2019-01-01", "Fabric", "Other Crew", "Somebody", city="Paris", country="France"),
]


def test_entities_group_promoters_by_name_and_venues_by_city() -> None:
    venues = {e.key: e for e in build_entities(EVENTS, REFERENCES, VENUE, CONFIG.regions)}
    assert set(venues) == {
        "venue:clubguesthouse@bucharest",
        "venue:fabric@london",
        "venue:fabric@paris",
    }
    guesthouse = venues["venue:clubguesthouse@bucharest"]
    assert guesthouse.reference_artists == ("Petre Inspirescu", "Raresh", "Rhadoo")
    assert guesthouse.reference_events == 2
    assert guesthouse.last_reference_date == date(2026, 8, 1)
    assert (guesthouse.country, guesthouse.region) == ("Romania", "europe")
    promoters = {e.key for e in build_entities(EVENTS, REFERENCES, PROMOTER, CONFIG.regions)}
    assert promoters == {"promoter:sunwaves", "promoter:fabric", "promoter:othercrew"}


def test_rank_bookings_orders_by_score() -> None:
    ranking = rank_bookings(EVENTS, REFERENCES, CONFIG, today=TODAY)
    venues = [s.entity.key for s in ranking[VENUE]]
    assert venues[0] == "venue:clubguesthouse@bucharest"
    top = ranking[VENUE][0]
    assert top.breakdown == {"affinity": 1.0, "activity": 1.0, "recency": 1.0, "region": 1.0}
    assert top.score == 100.0
    paris = next(s for s in ranking[VENUE] if s.entity.key == "venue:fabric@paris")
    assert paris.breakdown["affinity"] == 0.0 and paris.breakdown["recency"] == 0.0


def test_no_references_gives_zero_affinity_but_keeps_entities() -> None:
    ranking = rank_bookings(EVENTS, frozenset(), CONFIG, today=TODAY)
    assert len(ranking[PROMOTER]) == 3
    assert all(s.breakdown["affinity"] == 0.0 for s in ranking[PROMOTER])


def test_events_without_promoter_are_skipped_for_promoters() -> None:
    lonely = event("2026-01-01", "Kiosk", "", "Raresh")
    assert build_entities([lonely], REFERENCES, PROMOTER, CONFIG.regions) == []
    assert len(build_entities([lonely], REFERENCES, VENUE, CONFIG.regions)) == 1


def test_suggest_artists_from_top_labels() -> None:
    def release(rid: int, label: str, artist: str) -> DiscogsRelease:
        return DiscogsRelease(rid, label, artist, "T", 2025, "Romania", ("Minimal",))

    releases = [
        release(1, "Welter Records", "Raresh, Rhadoo (2)"),
        release(2, "Pirka", "Raresh"),
        release(3, "Pirka", "Various"),
        release(4, "Pirka", "Gisco"),
        DiscogsRelease(5, "Pirka", "Old Name", "T", 2018, "Romania", ("Minimal",)),
    ]
    groups = group_by_label([], releases, CONFIG)
    config = replace(CONFIG, scoring=replace(CONFIG.scoring, min_scene_releases=1))
    scores = score_labels(
        signals_from_groups(groups, config),
        config.scoring,
        target_regions=config.regions.target,
        current_year=2026,
    )
    suggestions = suggest_artists(scores, groups, config, known={"rhadoo"})
    assert [(s.name, s.releases, len(s.labels)) for s in suggestions] == [("Raresh", 2, 2)]


def test_doctests() -> None:
    result = doctest.testmod(booking_scores)
    assert result.attempted > 0 and result.failed == 0


def test_export_rows_include_tracking() -> None:
    ranking = rank_bookings(EVENTS, REFERENCES, CONFIG, today=TODAY)
    tracking = {"promoter:sunwaves": {"contact": "@sunwaves", "status": "sent"}}
    rows = booking_scores.export_rows(ranking, tracking)
    assert [row["kind"] for row in rows] == ["promoter"] * 3 + ["venue"] * 3
    sunwaves = next(row for row in rows if row["key"] == "promoter:sunwaves")
    assert (sunwaves["rank"], sunwaves["contact"], sunwaves["status"]) == ("1", "@sunwaves", "sent")
    assert sunwaves["reference_artists"] == "Petre Inspirescu; Raresh; Rhadoo"
    assert set(rows[0]) == set(booking_scores.BOOKING_EXPORT_COLUMNS)
