"""Spreadsheet-ready CSV export that preserves the columns the team fills in by hand.

Rows are matched across exports by the ``key`` column (the normalised label key), so a label
keeps its manual notes even when its displayed name changes. Labels that drop out of the
ranking but carry manual notes are kept at the end, unranked, so nothing typed is lost.
"""

from __future__ import annotations

import csv
import os
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from urllib.parse import urlencode

from label_scout.models import LabelScore

FILE_MODE = 0o644  # mkstemp creates 0o600; the export is meant to be shared
ENCODING = "utf-8-sig"  # UTF-8 with BOM: accents display correctly when opened in Excel

AUTO_COLUMNS: tuple[str, ...] = (
    "rank",
    "label",
    "score",
    "fan_overlap",
    "scene_releases",
    "distinct_artists",
    "last_year",
    "country",
    "region",
    "bandcamp_url",
    "discogs_url",
    "discogs_contact",
    "sources",
    "already_released",
    "score_fan",
    "score_scene",
    "score_openness",
    "score_recency",
    "score_region",
)
MANUAL_COLUMNS: tuple[str, ...] = (
    "demo_contact",
    "demo_policy",
    "status",
    "sent_date",
    "follow_up_date",
    "notes",
)
KEY_COLUMN = "key"
COLUMNS: tuple[str, ...] = (*AUTO_COLUMNS, *MANUAL_COLUMNS, KEY_COLUMN)

BREAKDOWN_COLUMNS: Mapping[str, str] = {
    "score_fan": "fan_overlap",
    "score_scene": "scene_activity",
    "score_openness": "openness",
    "score_recency": "recency",
    "score_region": "region",
}
DISCOGS_LABEL_SEARCH = "https://www.discogs.com/search/"

Row = dict[str, str]


def export_csv(
    scores: Sequence[LabelScore],
    path: Path,
    overrides: Mapping[str, Row] | None = None,
    contacts: Mapping[str, str] | None = None,
) -> int:
    """Write the ranking to ``path``, keeping manual columns of an existing file.

    ``overrides`` (``{key: manual columns}``, from the dashboard's tracking file) wins over
    the values found in the existing file. ``contacts`` (``{key: emails}``) fills the
    ``discogs_contact`` column. Returns the number of rows written.
    """
    manual = read_manual_columns(path) | dict(overrides or {})
    rows = merge_manual_columns(build_rows(scores, contacts), manual)
    write_csv(path, rows)
    return len(rows)


def build_rows(
    scores: Iterable[LabelScore], contacts: Mapping[str, str] | None = None
) -> list[Row]:
    """Convert scores to CSV rows (manual columns empty)."""
    contacts = contacts or {}
    rows = []
    for rank, entry in enumerate(scores, start=1):
        s = entry.signals
        row: Row = {
            "rank": str(rank),
            "label": s.display_name,
            "score": f"{entry.score:.1f}",
            "fan_overlap": str(s.fan_overlap),
            "scene_releases": str(s.scene_releases),
            "distinct_artists": str(s.distinct_artists),
            "last_year": "" if s.last_year is None else str(s.last_year),
            "country": s.country or "",
            "region": s.region,
            "bandcamp_url": f"https://{s.bandcamp_account}.bandcamp.com"
            if s.bandcamp_account
            else "",
            "discogs_url": discogs_search_url(s.discogs_name or s.display_name),
            "discogs_contact": contacts.get(s.key, ""),
            "sources": "+".join(s.sources),
            "already_released": "yes" if s.already_released else "no",
            **{
                column: f"{entry.breakdown[component]:.2f}"
                for column, component in BREAKDOWN_COLUMNS.items()
            },
            **dict.fromkeys(MANUAL_COLUMNS, ""),
            KEY_COLUMN: s.key,
        }
        rows.append(row)
    return rows


def discogs_search_url(name: str) -> str:
    """Discogs label search URL for ``name``.

    >>> discogs_search_url("Welter Records")
    'https://www.discogs.com/search/?q=Welter+Records&type=label'
    """
    return f"{DISCOGS_LABEL_SEARCH}?{urlencode({'q': name, 'type': 'label'})}"


def read_manual_columns(path: Path) -> dict[str, Row]:
    """Return ``{key: manual columns}`` from an existing export (empty if absent).

    Rows with no manual value are skipped. Files exported before the ``key`` column existed
    fall back to the ``label`` column.
    """
    if not path.is_file():
        return {}
    with path.open(encoding=ENCODING, newline="") as handle:
        manual: dict[str, Row] = {}
        for raw in csv.DictReader(handle):
            values = {column: (raw.get(column) or "").strip() for column in MANUAL_COLUMNS}
            key = (raw.get(KEY_COLUMN) or raw.get("label") or "").strip()
            if key and any(values.values()):
                manual[key] = values | {"label": (raw.get("label") or "").strip()}
    return manual


def merge_manual_columns(rows: Sequence[Row], manual: Mapping[str, Row]) -> list[Row]:
    """Copy manual values onto matching rows; append unmatched annotated labels unranked."""
    merged = []
    for row in rows:
        values = manual.get(row[KEY_COLUMN])
        merged.append(row | _manual_only(values) if values else dict(row))
    ranked_keys = {row[KEY_COLUMN] for row in rows}
    for key, values in manual.items():
        if key not in ranked_keys:
            orphan = dict.fromkeys(COLUMNS, "") | _manual_only(values)
            merged.append(orphan | {"label": values.get("label", ""), KEY_COLUMN: key})
    return merged


def write_csv(path: Path, rows: Iterable[Row], fieldnames: Sequence[str] = COLUMNS) -> None:
    """Write rows atomically (temp file + rename) so a crash never leaves a half file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding=ENCODING, newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        Path(temp_name).chmod(FILE_MODE)
        Path(temp_name).replace(path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def _manual_only(values: Mapping[str, str]) -> Row:
    return {column: values.get(column, "") for column in MANUAL_COLUMNS}
