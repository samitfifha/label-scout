"""Rank promoters and clubs from the events, and suggest reference artists. Pure functions.

A promoter is identified by its name (collectives travel), a club by its name and city
(two clubs can share a name). Each gets four components between 0 and 1:

* ``affinity``: distinct reference artists it booked, ``log1p(n) / log1p(max)``;
* ``activity``: its events with at least one reference artist, same formula;
* ``recency``: 1 if its last such event is within a year (or upcoming), 0.5 within two
  years, 0.2 older;
* ``region``: 1 in a target region, 0.5 unknown, 0 elsewhere (same as for labels).

``score = 100 * sum(weight * component)``, weights from ``config.yaml`` (``bookings``).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from label_scout.aggregate import LabelGroups, is_scene_release, most_common
from label_scout.bookings import Event, artist_key
from label_scout.config import Config, RegionsConfig
from label_scout.models import LabelScore
from label_scout.normalize import clean_label_name, compact_name
from label_scout.scoring import log_ratio, region_fit
from label_scout.tracking import BOOKING_TRACKING

PROMOTER = "promoter"
VENUE = "venue"
KINDS = (PROMOTER, VENUE)
RECENT_DAYS = 365
OLDER_DAYS = 2 * 365
VARIOUS_ARTISTS = frozenset({"various", "variousartists"})


@dataclass(frozen=True)
class BookingEntity:
    """A promoter or a club, with the events it organised or hosted."""

    kind: str  # promoter | venue
    key: str
    name: str
    city: str
    country: str
    region: str
    events: tuple[Event, ...]
    reference_events: int  # events with at least one reference artist
    reference_artists: tuple[str, ...]  # distinct reference artists booked (display names)
    last_reference_date: date | None


@dataclass(frozen=True)
class BookingScore:
    """A scored promoter or club with its 0-1 breakdown."""

    entity: BookingEntity
    score: float
    breakdown: Mapping[str, float]


@dataclass(frozen=True)
class ArtistSuggestion:
    """An artist releasing on top-ranked labels, proposed as a reference."""

    name: str
    labels: tuple[str, ...]  # top labels the artist released on, best first
    releases: int


def entity_key(kind: str, name: str, city: str) -> str:
    """Key of a promoter (by name) or a club (by name and city).

    >>> entity_key("venue", "Club Guesthouse", "Bucharest")
    'venue:clubguesthouse@bucharest'
    >>> entity_key("promoter", "Sunwaves", "Mamaia")
    'promoter:sunwaves'
    """
    if kind == VENUE:
        return f"{VENUE}:{compact_name(name)}@{compact_name(city)}"
    return f"{PROMOTER}:{compact_name(name)}"


def build_entities(
    events: Iterable[Event],
    references: Collection[str],
    kind: str,
    regions: RegionsConfig,
) -> list[BookingEntity]:
    """Group events by promoter or club; ``references`` are reference artist keys."""
    grouped: dict[str, list[Event]] = defaultdict(list)
    for event in events:
        name = event.promoter if kind == PROMOTER else event.venue
        if name and compact_name(name):
            grouped[entity_key(kind, name, event.city)].append(event)
    return [_entity(kind, key, group, references, regions) for key, group in grouped.items()]


def _entity(
    kind: str,
    key: str,
    events: Sequence[Event],
    references: Collection[str],
    regions: RegionsConfig,
) -> BookingEntity:
    names = Counter(e.promoter if kind == PROMOTER else e.venue for e in events)
    country = most_common(Counter(e.country for e in events if e.country))
    booked: dict[str, str] = {}
    reference_dates = []
    for event in events:
        matches = [artist for artist in event.lineup if artist_key(artist) in references]
        for artist in matches:
            booked.setdefault(artist_key(artist), artist)
        if matches:
            reference_dates.append(event.date)
    return BookingEntity(
        kind=kind,
        key=key,
        name=most_common(names) or "",
        city=most_common(Counter(e.city for e in events if e.city)) or "",
        country=country or "",
        region=regions.region_of(country),
        events=tuple(sorted(events, key=lambda e: e.date, reverse=True)),
        reference_events=len(reference_dates),
        reference_artists=tuple(sorted(booked.values(), key=str.casefold)),
        last_reference_date=max(reference_dates, default=None),
    )


def score_entities(
    entities: Iterable[BookingEntity],
    weights: Mapping[str, float],
    target_regions: Collection[str],
    *,
    today: date,
) -> list[BookingScore]:
    """Score and sort (score desc, then reference artists desc, then name)."""
    entities = list(entities)
    max_artists = max((len(e.reference_artists) for e in entities), default=0)
    max_events = max((e.reference_events for e in entities), default=0)
    scores = []
    for entity in entities:
        breakdown = {
            "affinity": log_ratio(len(entity.reference_artists), max_artists),
            "activity": log_ratio(entity.reference_events, max_events),
            "recency": booking_recency(entity.last_reference_date, today),
            "region": region_fit(entity.region, target_regions),
        }
        total = sum(weights[name] * value for name, value in breakdown.items())
        scores.append(BookingScore(entity, round(100 * total, 1), breakdown))
    return sorted(
        scores,
        key=lambda s: (-s.score, -len(s.entity.reference_artists), s.entity.name.casefold()),
    )


def booking_recency(last: date | None, today: date) -> float:
    """1 within a year (or upcoming), 0.5 within two years, 0.2 older, 0 with no reference.

    >>> [booking_recency(d, date(2026, 10, 1)) for d in (date(2026, 12, 1), date(2025, 1, 1),
    ...  date(2020, 1, 1), None)]
    [1.0, 0.5, 0.2, 0.0]
    """
    if last is None:
        return 0.0
    age = (today - last).days
    if age <= RECENT_DAYS:
        return 1.0
    if age <= OLDER_DAYS:
        return 0.5
    return 0.2


def rank_bookings(
    events: Iterable[Event], references: Collection[str], config: Config, *, today: date
) -> dict[str, list[BookingScore]]:
    """``{"promoter": [...], "venue": [...]}`` rankings from the events."""
    events = list(events)
    return {
        kind: score_entities(
            build_entities(events, references, kind, config.regions),
            config.bookings.weights,
            config.regions.target,
            today=today,
        )
        for kind in KINDS
    }


def suggest_artists(
    scores: Sequence[LabelScore],
    groups: LabelGroups,
    config: Config,
    known: Collection[str],
    *,
    limit: int = 30,
) -> list[ArtistSuggestion]:
    """Artists releasing (in the scene window) on the top labels, most labels first.

    ``known`` are artist keys already confirmed or dismissed; the artist's own names are
    never suggested. Multi-artist credits (``"A, B"``) are split.
    """
    own = {artist_key(name) for name in (config.artist.name, *config.artist.aliases)}
    top = [s for s in scores if not s.signals.already_released][: config.bookings.suggestion_labels]
    labels: dict[str, list[str]] = defaultdict(list)
    releases: Counter[str] = Counter()
    names: dict[str, Counter[str]] = defaultdict(Counter)
    for entry in top:
        for release in groups.discogs.get(entry.signals.key, []):
            if not is_scene_release(release, config.discogs):
                continue
            for credit in split_credit(release.artist):
                key = artist_key(credit)
                if not key or key in VARIOUS_ARTISTS or key in own or key in known:
                    continue
                names[key][credit] += 1
                releases[key] += 1
                if entry.signals.display_name not in labels[key]:
                    labels[key].append(entry.signals.display_name)
    ranked = sorted(releases, key=lambda k: (-len(labels[k]), -releases[k], k))
    return [
        ArtistSuggestion(most_common(names[key]) or key, tuple(labels[key]), releases[key])
        for key in ranked[:limit]
    ]


def split_credit(credit: str | None) -> tuple[str, ...]:
    """Split a Discogs credit on commas and drop duplicate suffixes.

    >>> split_credit("Raresh, Rhadoo (2)")
    ('Raresh', 'Rhadoo')
    """
    if not credit:
        return ()
    return tuple(clean_label_name(part) for part in credit.split(",") if part.strip())


BOOKING_EXPORT_COLUMNS: tuple[str, ...] = (
    "rank",
    "kind",
    "name",
    "city",
    "country",
    "region",
    "score",
    "reference_artists_count",
    "reference_artists",
    "reference_events",
    "events",
    "last_reference_date",
    *BOOKING_TRACKING.manual_columns,
    "key",
)


def export_rows(
    ranking: Mapping[str, Sequence[BookingScore]], tracking: Mapping[str, Mapping[str, str]]
) -> list[dict[str, str]]:
    """Rows of the bookings CSV: promoters then clubs, with their tracking values."""
    rows = []
    for kind in KINDS:
        for rank, entry in enumerate(ranking.get(kind, ()), start=1):
            entity = entry.entity
            tracked = tracking.get(entity.key, {})
            rows.append(
                {
                    "rank": str(rank),
                    "kind": kind,
                    "name": entity.name,
                    "city": entity.city,
                    "country": entity.country,
                    "region": entity.region,
                    "score": f"{entry.score:.1f}",
                    "reference_artists_count": str(len(entity.reference_artists)),
                    "reference_artists": "; ".join(entity.reference_artists),
                    "reference_events": str(entity.reference_events),
                    "events": str(len(entity.events)),
                    "last_reference_date": entity.last_reference_date.isoformat()
                    if entity.last_reference_date
                    else "",
                    **{
                        column: tracked.get(column, "")
                        for column in BOOKING_TRACKING.manual_columns
                    },
                    "key": entity.key,
                }
            )
    return rows
