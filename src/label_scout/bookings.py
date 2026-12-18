"""Bookings data entered in the dashboard: events and reference artists (v2).

No event platform offers open access (Resident Advisor has no public API, Bandsintown and
Songkick keys are restricted), so events are added by hand or imported from a CSV file, and
the tool ranks the promoters and clubs (see ``booking_scores.py``).

* ``data/events.csv``: one row per event (date, city, country, venue, promoter, lineup, ...);
* ``data/reference_artists.csv``: artists at a level and sound close to the artist's,
  confirmed (``reference``) or hidden from the suggestions (``dismissed``).

Pure functions: persistence lives in ``stores.py``.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urlencode

from label_scout.normalize import clean_label_name, compact_name
from label_scout.tracking import BOM

EVENT_COLUMNS: tuple[str, ...] = (
    "id",
    "date",
    "city",
    "country",
    "venue",
    "promoter",
    "lineup",
    "url",
    "note",
    "added_at",
)
ARTIST_COLUMNS: tuple[str, ...] = ("name", "status", "note", "added_at")
IMPORT_COLUMNS: tuple[str, ...] = (
    "date",
    "city",
    "country",
    "venue",
    "promoter",
    "lineup",
    "url",
    "note",
)
LINEUP_SEPARATOR = "; "
STATUS_REFERENCE = "reference"
STATUS_DISMISSED = "dismissed"
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y")

# Accepted spellings of the import columns (compared after compacting: "Club name" = clubname).
COLUMN_ALIASES: Mapping[str, str] = {
    "date": "date",
    "day": "date",
    "city": "city",
    "town": "city",
    "country": "country",
    "venue": "venue",
    "club": "venue",
    "clubname": "venue",
    "location": "venue",
    "promoter": "promoter",
    "organiser": "promoter",
    "organizer": "promoter",
    "collective": "promoter",
    "party": "promoter",
    "lineup": "lineup",
    "artists": "lineup",
    "djs": "lineup",
    "url": "url",
    "link": "url",
    "ralink": "url",
    "note": "note",
    "notes": "note",
}
_LINEUP_SPLIT = re.compile(r"\s*(?:\n|;|\|)\s*")


class BookingsError(ValueError):
    """Raised for an invalid event, artist or bookings file."""


@dataclass(frozen=True)
class Event:
    """One event where reference artists played."""

    date: date
    city: str
    country: str
    venue: str
    promoter: str
    lineup: tuple[str, ...]
    url: str = ""
    note: str = ""
    added_at: str = ""

    @property
    def id(self) -> str:
        """Stable id: the link when there is one, else date, city, venue and promoter."""
        basis = self.url or "|".join(
            (self.date.isoformat(), *map(compact_name, (self.city, self.venue, self.promoter)))
        )
        return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class ReferenceArtist:
    """An artist confirmed as a reference, or a dismissed suggestion."""

    name: str
    status: str = STATUS_REFERENCE
    note: str = ""
    added_at: str = ""

    @property
    def key(self) -> str:
        return artist_key(self.name)


@dataclass(frozen=True)
class ImportResult:
    """Events read from an import file, and one message per rejected row."""

    events: tuple[Event, ...]
    errors: tuple[str, ...] = field(default_factory=tuple)


# --- events --------------------------------------------------------------------------------


def make_event(fields: Mapping[str, str], added_at: str = "") -> Event:
    """Build a validated event from raw text fields (form or import row)."""
    values = {name: str(fields.get(name) or "").strip() for name in IMPORT_COLUMNS}
    if not values["date"]:
        raise BookingsError("the date is missing")
    if not values["venue"] and not values["promoter"]:
        raise BookingsError("give at least the venue or the promoter")
    lineup = split_lineup(values["lineup"])
    if not lineup:
        raise BookingsError("the lineup is empty")
    if values["url"] and not values["url"].startswith(("http://", "https://")):
        raise BookingsError("the link must start with https://")
    return Event(
        date=parse_date(values["date"]),
        city=values["city"],
        country=values["country"],
        venue=values["venue"],
        promoter=values["promoter"],
        lineup=lineup,
        url=values["url"],
        note=values["note"],
        added_at=added_at,
    )


def parse_date(text: str) -> date:
    """Read a date written as 2026-05-30, 30/05/2026, 30.05.2026 or 30-05-2026."""
    for pattern in DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), pattern).date()
        except ValueError:
            continue
    raise BookingsError(f"unreadable date {text!r} (use 2026-05-30 or 30/05/2026)")


def split_lineup(text: str) -> tuple[str, ...]:
    """Split a lineup on new lines, ``;`` or ``|`` (or commas when none of those is used).

    >>> split_lineup("Raresh; Rhadoo | Petre Inspirescu")
    ('Raresh', 'Rhadoo', 'Petre Inspirescu')
    >>> split_lineup("Raresh, Rhadoo, raresh")
    ('Raresh', 'Rhadoo')
    """
    parts = _LINEUP_SPLIT.split(text) if _LINEUP_SPLIT.search(text) else text.split(",")
    unique: dict[str, str] = {}
    for part in (p.strip() for p in parts):
        if part and artist_key(part):
            unique.setdefault(artist_key(part), part)
    return tuple(unique.values())


def parse_events(text: str | None) -> dict[str, Event]:
    """Parse ``events.csv`` content into ``{id: event}``."""
    if not text:
        return {}
    events = {}
    for number, raw in enumerate(csv.DictReader(io.StringIO(text.removeprefix(BOM))), start=2):
        try:
            event = make_event(raw, added_at=(raw.get("added_at") or "").strip())
        except BookingsError as exc:
            raise BookingsError(f"events file, line {number}: {exc}") from exc
        events[event.id] = event
    return events


def dump_events(events: Mapping[str, Event]) -> str:
    """Serialise events, most recent first, with a BOM for Excel."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=EVENT_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for event in sorted(events.values(), key=lambda e: (e.date, e.id), reverse=True):
        writer.writerow(
            {
                "id": event.id,
                "date": event.date.isoformat(),
                "city": event.city,
                "country": event.country,
                "venue": event.venue,
                "promoter": event.promoter,
                "lineup": LINEUP_SEPARATOR.join(event.lineup),
                "url": event.url,
                "note": event.note,
                "added_at": event.added_at,
            }
        )
    return BOM + buffer.getvalue()


def add_events(
    events: Mapping[str, Event], new: Iterable[Event]
) -> tuple[dict[str, Event], int, int]:
    """Return ``(merged events, added count, duplicate count)``; duplicates keep the old row."""
    merged = dict(events)
    added = duplicates = 0
    for event in new:
        if event.id in merged:
            duplicates += 1
        else:
            merged[event.id] = event
            added += 1
    return merged, added, duplicates


def import_events_csv(text: str, added_at: str = "") -> ImportResult:
    """Read events from a CSV export (e.g. a Google Sheet); bad rows are reported, not fatal.

    Column names are matched loosely (``Club`` is the venue, ``Organiser`` the promoter,
    ``Artists`` the lineup...). Comma, semicolon and tab separated files are accepted.
    """
    content = text.removeprefix(BOM)
    if not content.strip():
        raise BookingsError("the file is empty")
    try:
        dialect = csv.Sniffer().sniff(content.splitlines()[0], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(content), dialect=dialect)
    mapping = {
        header: COLUMN_ALIASES[compact_name(header)]
        for header in reader.fieldnames or ()
        if compact_name(header) in COLUMN_ALIASES
    }
    missing = {"date", "lineup"} - set(mapping.values())
    if missing:
        raise BookingsError(
            f"missing column(s): {', '.join(sorted(missing))} "
            f"(expected: {', '.join(IMPORT_COLUMNS)})"
        )
    events, errors = [], []
    for number, raw in enumerate(reader, start=2):
        fields = {target: raw.get(source) or "" for source, target in mapping.items()}
        if not any(value.strip() for value in fields.values()):
            continue
        try:
            events.append(make_event(fields, added_at))
        except BookingsError as exc:
            errors.append(f"line {number}: {exc}")
    return ImportResult(tuple(events), tuple(errors))


def import_template() -> str:
    """An example import file to download and fill in."""
    return BOM + (
        ",".join(IMPORT_COLUMNS)
        + "\n2026-05-30,Bucharest,Romania,Club Guesthouse,Sunwaves,"
        + '"Raresh; Rhadoo",https://ra.co/events/0000000,example row: replace me\n'
    )


# --- reference artists ---------------------------------------------------------------------


def artist_key(name: str) -> str:
    """Key matching an artist across lineups and Discogs credits (case, accents, ``(2)``)."""
    return compact_name(clean_label_name(name))


def parse_artists(text: str | None) -> dict[str, ReferenceArtist]:
    """Parse ``reference_artists.csv`` content into ``{key: artist}``."""
    if not text:
        return {}
    artists = {}
    for raw in csv.DictReader(io.StringIO(text.removeprefix(BOM))):
        name = (raw.get("name") or "").strip()
        status = (raw.get("status") or STATUS_REFERENCE).strip()
        if not name or not artist_key(name):
            continue
        if status not in (STATUS_REFERENCE, STATUS_DISMISSED):
            raise BookingsError(f"unknown artist status {status!r} for {name}")
        artist = ReferenceArtist(
            name=name,
            status=status,
            note=(raw.get("note") or "").strip(),
            added_at=(raw.get("added_at") or "").strip(),
        )
        artists[artist.key] = artist
    return artists


def dump_artists(artists: Mapping[str, ReferenceArtist]) -> str:
    """Serialise artists sorted by name, with a BOM for Excel."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=ARTIST_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for artist in sorted(artists.values(), key=lambda a: a.name.casefold()):
        writer.writerow(
            {
                "name": artist.name,
                "status": artist.status,
                "note": artist.note,
                "added_at": artist.added_at,
            }
        )
    return BOM + buffer.getvalue()


def set_artist(
    artists: Mapping[str, ReferenceArtist], artist: ReferenceArtist
) -> dict[str, ReferenceArtist]:
    """Add or replace an artist (confirm, dismiss or re-add)."""
    if not artist.name.strip() or not artist_key(artist.name):
        raise BookingsError("enter an artist name")
    if artist.status not in (STATUS_REFERENCE, STATUS_DISMISSED):
        raise BookingsError(f"unknown artist status {artist.status!r}")
    return {**artists, artist.key: artist}


def remove_artist(artists: Mapping[str, ReferenceArtist], key: str) -> dict[str, ReferenceArtist]:
    """Forget an artist entirely (it can be suggested again)."""
    return {k: a for k, a in artists.items() if k != key}


def reference_keys(artists: Mapping[str, ReferenceArtist]) -> frozenset[str]:
    """Keys of the confirmed reference artists."""
    return frozenset(key for key, a in artists.items() if a.status == STATUS_REFERENCE)


def research_links(name: str) -> dict[str, str]:
    """Where to look up an artist's past gigs (Resident Advisor) and music (Bandcamp).

    >>> research_links("Petre Inspirescu")["RA"]
    'https://ra.co/search?query=Petre+Inspirescu'
    """
    return {
        "RA": f"https://ra.co/search?{urlencode({'query': name})}",
        "Bandcamp": f"https://bandcamp.com/search?{urlencode({'q': name, 'item_type': 'b'})}",
    }
