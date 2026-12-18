"""Tracking edited in the dashboard: one CSV row per tracked key (a label, a promoter, a club).

* labels (``data/tracking.csv``): demo contact, policy, status, dates, notes; the label CSV
  export copies these values into its manual columns;
* bookings (``data/booking_tracking.csv``): contact, status, dates, notes per promoter/club.

Kept apart from the ranking exports so the dashboard and the weekly update never write the
same file. Pure functions: persistence lives in ``stores.py``.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from dataclasses import dataclass

from label_scout.export import KEY_COLUMN, MANUAL_COLUMNS

STATUS_OPTIONS: tuple[str, ...] = ("", "to contact", "sent", "replied", "signed", "rejected")
POLICY_OPTIONS: tuple[str, ...] = ("", "email", "LabelRadar", "Trackstack", "closed")
BOOKING_STATUS_OPTIONS: tuple[str, ...] = (
    "",
    "to contact",
    "sent",
    "replied",
    "booked",
    "declined",
)

BOM = "﻿"  # lets Excel detect UTF-8

Row = dict[str, str]


@dataclass(frozen=True)
class TrackingSchema:
    """The editable columns of one tracking file."""

    manual_columns: tuple[str, ...]
    name_column: str = "label"

    @property
    def columns(self) -> tuple[str, ...]:
        return (KEY_COLUMN, self.name_column, *self.manual_columns, "updated_at")


LABEL_TRACKING = TrackingSchema(MANUAL_COLUMNS)
BOOKING_TRACKING = TrackingSchema(
    ("contact", "status", "sent_date", "follow_up_date", "notes"), name_column="name"
)


def parse_tracking(text: str | None, schema: TrackingSchema = LABEL_TRACKING) -> dict[str, Row]:
    """Parse tracking CSV content into ``{key: row}`` (``None`` means no rows)."""
    if not text:
        return {}
    rows: dict[str, Row] = {}
    for raw in csv.DictReader(io.StringIO(text.removeprefix(BOM))):
        key = (raw.get(KEY_COLUMN) or "").strip()
        if key:
            rows[key] = {column: (raw.get(column) or "").strip() for column in schema.columns}
    return rows


def dump_tracking(rows: Mapping[str, Row], schema: TrackingSchema = LABEL_TRACKING) -> str:
    """Serialise rows (sorted by key for stable diffs) with a BOM for Excel."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=schema.columns, lineterminator="\n")
    writer.writeheader()
    for key in sorted(rows):
        writer.writerow({column: rows[key].get(column, "") for column in schema.columns})
    return BOM + buffer.getvalue()


def set_tracking(
    rows: Mapping[str, Row],
    key: str,
    name: str,
    values: Mapping[str, str],
    updated_at: str,
    schema: TrackingSchema = LABEL_TRACKING,
) -> dict[str, Row]:
    """Return ``rows`` with the manual values of ``key`` replaced (row removed if all empty)."""
    unknown = set(values) - set(schema.manual_columns)
    if unknown:
        raise ValueError(f"not tracking columns: {', '.join(sorted(unknown))}")
    cleaned = {column: str(values.get(column, "")).strip() for column in schema.manual_columns}
    updated = dict(rows)
    if any(cleaned.values()):
        updated[key] = {
            KEY_COLUMN: key,
            schema.name_column: name,
            **cleaned,
            "updated_at": updated_at,
        }
    else:
        updated.pop(key, None)
    return updated


def manual_values(rows: Mapping[str, Row]) -> dict[str, Row]:
    """``{key: manual columns + label}`` in the shape the label CSV export merges."""
    return {
        key: {column: row.get(column, "") for column in (*MANUAL_COLUMNS, "label")}
        for key, row in rows.items()
    }
