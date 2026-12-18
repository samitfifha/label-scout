from __future__ import annotations

import csv
import doctest
from pathlib import Path

from label_scout import export
from label_scout.export import COLUMNS, ENCODING, MANUAL_COLUMNS, export_csv
from label_scout.models import LabelScore, LabelSignals

BREAKDOWN = {
    "fan_overlap": 1.0,
    "scene_activity": 0.5,
    "openness": 0.25,
    "recency": 1.0,
    "region": 0.5,
}


def score(key: str, name: str, value: float = 50.0, **overrides: object) -> LabelScore:
    values: dict[str, object] = {
        "key": key,
        "display_name": name,
        "bandcamp_account": key,
        "discogs_name": name,
        "fan_overlap": 3,
        "bandcamp_items": 5,
        "scene_releases": 4,
        "discogs_releases": 10,
        "distinct_artists": 6,
        "last_year": 2025,
        "country": "Romania",
        "region": "europe",
        "already_released": False,
        "sources": ("bandcamp", "discogs"),
    }
    signals = LabelSignals(**(values | overrides))  # type: ignore[arg-type]
    return LabelScore(signals=signals, score=value, breakdown=BREAKDOWN)


def read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding=ENCODING, newline="") as handle:
        return list(csv.DictReader(handle))


def annotate(path: Path, key: str, **values: str) -> None:
    rows = read(path)
    for row in rows:
        if row["key"] == key:
            row.update(values)
    export.write_csv(path, rows)


def test_export_writes_all_columns(tmp_path: Path) -> None:
    path = tmp_path / "out" / "labels.csv"
    assert export_csv([score("welter", "Welter Records", 61.3)], path) == 1
    [row] = read(path)
    assert list(row) == list(COLUMNS)
    assert row["rank"] == "1"
    assert row["score"] == "61.3"
    assert row["bandcamp_url"] == "https://welter.bandcamp.com"
    assert row["discogs_url"] == "https://www.discogs.com/search/?q=Welter+Records&type=label"
    assert row["sources"] == "bandcamp+discogs"
    assert row["already_released"] == "no"
    assert (row["score_fan"], row["score_openness"]) == ("1.00", "0.25")
    assert all(row[column] == "" for column in MANUAL_COLUMNS)


def test_missing_values_are_empty(tmp_path: Path) -> None:
    path = tmp_path / "labels.csv"
    entry = score("x", "X", bandcamp_account=None, last_year=None, country=None)
    export_csv([entry], path)
    [row] = read(path)
    assert (row["bandcamp_url"], row["last_year"], row["country"]) == ("", "", "")


def test_manual_columns_survive_a_re_export(tmp_path: Path) -> None:
    path = tmp_path / "labels.csv"
    export_csv([score("welter", "welterrecords", 40.0), score("pirka", "Pirka", 50.0)], path)
    annotate(path, "welter", status="sent", notes="demo via email", sent_date="2026-10-20")

    # Next run: the label got a better name and a new rank, a new label appeared.
    rescored = [
        score("welter", "Welter Records", 70.0),
        score("pirka", "Pirka", 50.0),
        score("kolter", "Kolter", 45.0),
    ]
    export_csv(rescored, path)
    rows = {row["key"]: row for row in read(path)}
    assert rows["welter"]["label"] == "Welter Records"
    assert rows["welter"]["rank"] == "1"
    assert rows["welter"]["status"] == "sent"
    assert rows["welter"]["notes"] == "demo via email"
    assert rows["welter"]["sent_date"] == "2026-10-20"
    assert rows["kolter"]["notes"] == ""


def test_annotated_label_leaving_the_ranking_is_kept_unranked(tmp_path: Path) -> None:
    path = tmp_path / "labels.csv"
    export_csv([score("gone", "Gone Records"), score("stay", "Stay")], path)
    annotate(path, "gone", status="rejected")
    export_csv([score("stay", "Stay")], path)
    rows = read(path)
    assert [row["key"] for row in rows] == ["stay", "gone"]
    assert rows[1]["rank"] == "" and rows[1]["status"] == "rejected"
    assert rows[1]["label"] == "Gone Records"


def test_unannotated_label_leaving_the_ranking_is_dropped(tmp_path: Path) -> None:
    path = tmp_path / "labels.csv"
    export_csv([score("gone", "Gone"), score("stay", "Stay")], path)
    export_csv([score("stay", "Stay")], path)
    assert [row["key"] for row in read(path)] == ["stay"]


def test_legacy_file_without_key_column_matches_by_label(tmp_path: Path) -> None:
    path = tmp_path / "labels.csv"
    with path.open("w", encoding=ENCODING, newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["label", "status"])
        writer.writeheader()
        writer.writerow({"label": "pirka", "status": "to contact"})
    export_csv([score("pirka", "Pirka")], path)
    assert read(path)[0]["status"] == "to contact"


def test_no_temp_files_left_behind(tmp_path: Path) -> None:
    export_csv([score("a", "A")], tmp_path / "labels.csv")
    assert [p.name for p in tmp_path.iterdir()] == ["labels.csv"]


def test_doctests() -> None:
    result = doctest.testmod(export)
    assert result.attempted > 0 and result.failed == 0


def test_export_is_readable_by_others(tmp_path: Path) -> None:
    path = tmp_path / "labels.csv"
    export_csv([score("a", "A")], path)
    assert path.stat().st_mode & 0o777 == 0o644


def test_discogs_contact_column(tmp_path: Path) -> None:
    path = tmp_path / "labels.csv"
    export_csv([score("welter", "Welter")], path, contacts={"welter": "demo@welter.ro"})
    assert read(path)[0]["discogs_contact"] == "demo@welter.ro"
