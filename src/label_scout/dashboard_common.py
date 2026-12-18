"""Small helpers shared by the dashboard pages."""

from __future__ import annotations

from collections.abc import Sequence


def option_index(options: Sequence[str], value: str | None) -> int:
    """Index of ``value`` in ``options`` for a select box (first option if unknown)."""
    return options.index(value) if value in options else 0
