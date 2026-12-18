from __future__ import annotations

import doctest
from datetime import date

import pytest

from label_scout import bookings
from label_scout.bookings import (
    STATUS_DISMISSED,
    BookingsError,
    ReferenceArtist,
    add_events,
    dump_artists,
    dump_events,
    import_events_csv,
    make_event,
    parse_artists,
    parse_events,
    reference_keys,
    remove_artist,
    set_artist,
)
from label_scout.tracking import BOM

FIELDS = {
    "date": "30/05/2026",
    "city": "Bucharest",
    "country": "Romania",
    "venue": "Club Guesthouse",
    "promoter": "Sunwaves",
    "lineup": "Raresh; Rhadoo",
    "url": "https://ra.co/events/1",
}


def test_make_event() -> None:
    event = make_event(FIELDS, added_at="2026-10-25")
    assert event.date == date(2026, 5, 30)
    assert event.lineup == ("Raresh", "Rhadoo")
    assert len(event.id) == 12


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"date": ""}, "date is missing"),
        ({"date": "May 30"}, "unreadable date"),
        ({"venue": "", "promoter": ""}, "venue or the promoter"),
        ({"lineup": " ; "}, "lineup is empty"),
        ({"url": "ra.co/events/1"}, "https"),
    ],
)
def test_invalid_events(changes: dict[str, str], message: str) -> None:
    with pytest.raises(BookingsError, match=message):
        make_event(FIELDS | changes)


@pytest.mark.parametrize("text", ["2026-05-30", "30/05/2026", "30.05.2026", "30-05-2026"])
def test_date_formats(text: str) -> None:
    assert bookings.parse_date(text) == date(2026, 5, 30)


def test_event_id_uses_the_link_else_the_place_and_date() -> None:
    with_link = make_event(FIELDS)
    assert make_event(FIELDS | {"lineup": "Other"}).id == with_link.id
    no_link = make_event(FIELDS | {"url": ""})
    assert make_event(FIELDS | {"url": "", "venue": "CLUB guesthouse"}).id == no_link.id
    assert make_event(FIELDS | {"url": "", "date": "31/05/2026"}).id != no_link.id


def test_events_round_trip_and_dedupe() -> None:
    first = make_event(FIELDS)
    second = make_event(FIELDS | {"url": "https://ra.co/events/2", "date": "2026-06-01"})
    merged, added, duplicates = add_events({}, [first, second, first])
    assert (added, duplicates) == (2, 1)
    text = dump_events(merged)
    assert text.startswith(BOM)
    assert parse_events(text) == merged
    assert next(iter(parse_events(text).values())).date == date(2026, 6, 1)  # most recent first


def test_import_with_loose_headers_and_bad_rows() -> None:
    text = (
        "Date;Club;City;Country;Organiser;Artists;Link\n"
        "2026-05-30;Club Guesthouse;Bucharest;Romania;Sunwaves;Raresh, Rhadoo;https://ra.co/e/1\n"
        ";Fabric;London;UK;;Raresh;\n"
        ";;;;;;\n"
        "2026-06-02;Fabric;London;UK;;Raresh;https://ra.co/e/2\n"
    )
    result = import_events_csv(BOM + text, added_at="today")
    assert [e.venue for e in result.events] == ["Club Guesthouse", "Fabric"]
    assert result.events[0].lineup == ("Raresh", "Rhadoo")
    assert result.events[0].promoter == "Sunwaves"
    assert result.errors == ("line 3: the date is missing",)


@pytest.mark.parametrize(
    ("text", "message"), [("", "empty"), ("city,venue\nLondon,Fabric\n", "date, lineup")]
)
def test_import_errors(text: str, message: str) -> None:
    with pytest.raises(BookingsError, match=message):
        import_events_csv(text)


def test_template_imports_cleanly() -> None:
    result = import_events_csv(bookings.import_template())
    assert len(result.events) == 1 and result.errors == ()


def test_reference_artists() -> None:
    artists = set_artist({}, ReferenceArtist("Raresh", note="Romanian minimal"))
    artists = set_artist(artists, ReferenceArtist("Nervous Boy (2)", status=STATUS_DISMISSED))
    assert reference_keys(artists) == {"raresh"}
    parsed = parse_artists(dump_artists(artists))
    assert parsed == artists
    assert set_artist(parsed, ReferenceArtist("RARESH", status=STATUS_DISMISSED))[
        "raresh"
    ].status == (STATUS_DISMISSED)
    assert "raresh" not in remove_artist(parsed, "raresh")


@pytest.mark.parametrize("artist", [ReferenceArtist(" "), ReferenceArtist("X", status="maybe")])
def test_invalid_artists(artist: ReferenceArtist) -> None:
    with pytest.raises(BookingsError):
        set_artist({}, artist)


def test_doctests() -> None:
    result = doctest.testmod(bookings)
    assert result.attempted > 0 and result.failed == 0
