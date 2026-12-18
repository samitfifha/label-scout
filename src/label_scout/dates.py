"""ISO date helpers for values stored as text in CSV files."""

from __future__ import annotations

from datetime import date


def parse_iso_date(value: str | None) -> date | None:
    """A date from its ISO text, or ``None`` when empty or invalid.

    >>> parse_iso_date("2026-05-30"), parse_iso_date("30/05/2026"), parse_iso_date(None)
    (datetime.date(2026, 5, 30), None, None)
    """
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def iso_or_empty(value: date | None) -> str:
    """ISO text of a date, or an empty string."""
    return value.isoformat() if value else ""
