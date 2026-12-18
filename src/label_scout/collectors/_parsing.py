"""Defensive helpers for reading loosely-typed JSON from third-party sites."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def as_mapping(value: Any) -> Mapping[str, Any]:
    """Return ``value`` if it is a mapping, else an empty one."""
    return value if isinstance(value, Mapping) else {}


def optional_str(value: Any) -> str | None:
    """Return a stripped non-empty string, else ``None``."""
    if not isinstance(value, str):
        return None
    return value.strip() or None


def to_int(value: Any) -> int | None:
    """Return an int from an int or a digit string, else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None
