"""Immutable domain objects shared by collectors, storage, aggregation and scoring."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class BandcampFan:
    """A Bandcamp supporter discovered from a seed release."""

    username: str
    fan_id: int | None
    source_url: str
    status: str  # ok | private | error


@dataclass(frozen=True)
class BandcampItem:
    """One item (album/track) in a fan's collection."""

    username: str
    item_url: str
    account: str
    band_name: str | None = None
    item_title: str | None = None
    item_type: str | None = None


@dataclass(frozen=True)
class BandcampAccount:
    """Profile of a Bandcamp account, read from one of its release pages (enrichment)."""

    account: str
    name: str | None = None
    location: str | None = None  # e.g. "Bucharest, Romania"
    discogs_label: str | None = None  # matched Discogs label name, if any


@dataclass(frozen=True)
class DiscogsLabel:
    """A Discogs label page: identity, contact and links (demo contacts often live here)."""

    label_id: int
    name: str
    contact_info: str | None = None
    urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class TrackedLabel:
    """A label added from the dashboard, resolved by the tracked-labels collector."""

    url: str
    kind: str  # bandcamp | discogs
    account: str | None = None  # Bandcamp account
    discogs_name: str | None = None  # Discogs label name (given or matched)
    status: str = "ok"  # ok | error


@dataclass(frozen=True)
class DiscogsRelease:
    """One release returned by the Discogs database search."""

    release_id: int
    label: str
    artist: str | None = None
    title: str | None = None
    year: int | None = None
    country: str | None = None
    styles: tuple[str, ...] = ()
    catno: str | None = None


@dataclass(frozen=True)
class LabelSignals:
    """All signals collected for one label, merged across platforms."""

    key: str
    display_name: str
    bandcamp_account: str | None
    discogs_name: str | None
    fan_overlap: int
    bandcamp_items: int
    scene_releases: int  # Discogs releases in the target styles and years
    discogs_releases: int  # every known Discogs release (basis for openness)
    distinct_artists: int
    last_year: int | None
    country: str | None
    region: str  # europe | mena | other | unknown
    already_released: bool
    sources: tuple[str, ...]
    tracked: bool = False  # added from the dashboard: always ranked


@dataclass(frozen=True)
class LabelScore:
    """A scored label with the per-component breakdown (each component in [0, 1])."""

    signals: LabelSignals
    score: float
    breakdown: Mapping[str, float]
