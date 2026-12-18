from __future__ import annotations

import csv
from pathlib import Path

import pytest

from label_scout.export import ENCODING, export_csv
from label_scout.models import LabelScore, LabelSignals
from label_scout.tracking import (
    BOM,
    BOOKING_TRACKING,
    dump_tracking,
    manual_values,
    parse_tracking,
    set_tracking,
)

NOW = "2026-10-25T18:00:00+00:00"


def score(key: str, name: str) -> LabelScore:
    signals = LabelSignals(
        key=key,
        display_name=name,
        bandcamp_account=key,
        discogs_name=None,
        fan_overlap=2,
        bandcamp_items=2,
        scene_releases=0,
        discogs_releases=0,
        distinct_artists=1,
        last_year=None,
        country=None,
        region="unknown",
        already_released=False,
        sources=("bandcamp",),
    )
    breakdown = dict.fromkeys(
        ("fan_overlap", "scene_activity", "openness", "recency", "region"), 0.5
    )
    return LabelScore(signals, 50.0, breakdown)


def read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding=ENCODING, newline="") as handle:
        return list(csv.DictReader(handle))


def test_set_and_round_trip() -> None:
    rows = set_tracking({}, "welter", "Welter Records", {"status": "sent", "notes": " hi "}, NOW)
    text = dump_tracking(rows)
    assert text.startswith(BOM)
    parsed = parse_tracking(text)
    assert parsed["welter"]["status"] == "sent"
    assert parsed["welter"]["notes"] == "hi"
    assert parsed["welter"]["label"] == "Welter Records"
    assert parsed["welter"]["updated_at"] == NOW


def test_clearing_every_value_removes_the_row() -> None:
    rows = set_tracking({}, "welter", "Welter", {"status": "sent"}, NOW)
    assert set_tracking(rows, "welter", "Welter", {"status": ""}, NOW) == {}


def test_unknown_columns_are_refused() -> None:
    with pytest.raises(ValueError, match="score"):
        set_tracking({}, "k", "K", {"score": "100"}, NOW)


def test_rows_are_sorted_for_stable_diffs() -> None:
    rows = set_tracking({}, "b", "B", {"status": "sent"}, NOW)
    rows = set_tracking(rows, "a", "A", {"status": "sent"}, NOW)
    assert [line.split(",")[0] for line in dump_tracking(rows).splitlines()[1:]] == ["a", "b"]


@pytest.mark.parametrize("text", [None, "", BOM + "key,label\n"])
def test_empty_tracking(text: str | None) -> None:
    assert parse_tracking(text) == {}


def test_tracking_overrides_the_existing_export(tmp_path: Path) -> None:
    path = tmp_path / "labels.csv"
    export_csv([score("welter", "Welter")], path)
    rows = read(path)
    rows[0]["notes"] = "typed in the spreadsheet"
    with path.open("w", encoding=ENCODING, newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    tracking = set_tracking({}, "welter", "Welter", {"status": "replied"}, NOW)
    export_csv([score("welter", "Welter")], path, manual_values(tracking))
    [row] = read(path)
    assert row["status"] == "replied"
    assert row["notes"] == ""  # the dashboard row is authoritative for that label


def test_booking_schema_round_trip() -> None:
    rows = set_tracking(
        {},
        "promoter:kiosk",
        "Kiosk",
        {"contact": "@kiosk", "status": "sent"},
        NOW,
        BOOKING_TRACKING,
    )
    text = dump_tracking(rows, BOOKING_TRACKING)
    assert text.splitlines()[0].removeprefix(BOM).startswith("key,name,contact,status")
    assert parse_tracking(text, BOOKING_TRACKING)["promoter:kiosk"]["contact"] == "@kiosk"
    with pytest.raises(ValueError, match="demo_policy"):
        set_tracking({}, "k", "K", {"demo_policy": "email"}, NOW, BOOKING_TRACKING)
