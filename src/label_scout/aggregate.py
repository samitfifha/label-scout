"""Merge raw Bandcamp items and Discogs releases into one :class:`LabelSignals` per label.

A Bandcamp account and a Discogs label merge when their :func:`label_key` is equal, when
``config.aliases`` maps the account to a Discogs name, or when the enrichment step matched the
account to a Discogs label. Pure functions: no I/O.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from label_scout.config import Config, DiscogsConfig, RegionsConfig
from label_scout.models import (
    BandcampAccount,
    BandcampItem,
    DiscogsLabel,
    DiscogsRelease,
    LabelSignals,
    TrackedLabel,
)
from label_scout.normalize import (
    clean_label_name,
    country_from_location,
    extract_emails,
    is_non_country,
    label_key,
)

SOURCE_BANDCAMP = "bandcamp"
SOURCE_DISCOGS = "discogs"
TRACKED_OK = "ok"
VARIOUS_ARTISTS = frozenset({"various", "various artists"})
DOMINANT_BAND_NAME_SHARE = 0.5


@dataclass(frozen=True)
class LabelGroups:
    """Raw data grouped by label key, as used for scoring (and the dashboard detail view)."""

    bandcamp: Mapping[str, list[BandcampItem]]
    discogs: Mapping[str, list[DiscogsRelease]]
    profiles: Mapping[str, BandcampAccount]
    tracked: Mapping[str, TrackedLabel] = field(default_factory=dict)
    discogs_labels: Mapping[str, DiscogsLabel] = field(default_factory=dict)

    @property
    def keys(self) -> list[str]:
        return sorted(self.bandcamp.keys() | self.discogs.keys() | self.tracked.keys())


def group_by_label(
    items: Iterable[BandcampItem],
    releases: Iterable[DiscogsRelease],
    config: Config,
    accounts: Iterable[BandcampAccount] = (),
    tracked: Iterable[TrackedLabel] = (),
    discogs_labels: Iterable[DiscogsLabel] = (),
) -> LabelGroups:
    """Group items and releases by label key (manual aliases win over enrichment matches).

    Resolved tracked labels get a key too, so they exist even without items or releases.
    """
    profiles = {account.account: account for account in accounts}
    alias_keys = {
        account: label_key(profile.discogs_label)
        for account, profile in profiles.items()
        if profile.discogs_label
    }
    alias_keys |= {account: label_key(name) for account, name in config.aliases.items()}
    bandcamp_groups: dict[str, list[BandcampItem]] = defaultdict(list)
    for item in items:
        key = alias_keys.get(item.account) or label_key(item.account)
        if key:
            bandcamp_groups[key].append(item)
    discogs_groups: dict[str, list[DiscogsRelease]] = defaultdict(list)
    for release in releases:
        key = label_key(release.label)
        if key:
            discogs_groups[key].append(release)
    tracked_by_key = {}
    for label in tracked:
        if label.status != TRACKED_OK:
            continue
        account_key = alias_keys.get(label.account or "") or label_key(label.account or "")
        key = label_key(label.discogs_name) if label.discogs_name else account_key
        if key:
            tracked_by_key[key] = label
    pages = {label_key(page.name): page for page in discogs_labels if label_key(page.name)}
    return LabelGroups(dict(bandcamp_groups), dict(discogs_groups), profiles, tracked_by_key, pages)


def aggregate(
    items: Iterable[BandcampItem],
    releases: Iterable[DiscogsRelease],
    config: Config,
    accounts: Iterable[BandcampAccount] = (),
    tracked: Iterable[TrackedLabel] = (),
) -> list[LabelSignals]:
    """Return the merged signals of every label found on either platform or tracked."""
    groups = group_by_label(items, releases, config, accounts, tracked)
    return signals_from_groups(groups, config)


def signals_from_groups(groups: LabelGroups, config: Config) -> list[LabelSignals]:
    """Build one :class:`LabelSignals` per label key of ``groups``."""
    released_keys = {label_key(name) for name in config.artist.released_on}
    return [
        build_signals(
            key,
            groups.bandcamp.get(key, []),
            groups.discogs.get(key, []),
            profiles=groups.profiles,
            scene=config.discogs,
            regions=config.regions,
            already_released=key in released_keys,
            tracked=groups.tracked.get(key),
        )
        for key in groups.keys
    ]


def build_signals(
    key: str,
    items: Sequence[BandcampItem],
    releases: Sequence[DiscogsRelease],
    *,
    profiles: Mapping[str, BandcampAccount],
    scene: DiscogsConfig,
    regions: RegionsConfig,
    already_released: bool,
    tracked: TrackedLabel | None = None,
) -> LabelSignals:
    """Compute the signals of one label from its Bandcamp items and Discogs releases.

    ``scene_releases`` only counts releases in the configured years with a configured style;
    every other Discogs signal uses all known releases (enrichment fetches a label's full
    catalogue). ``distinct_artists`` counts Discogs artists when there are Discogs releases,
    else distinct Bandcamp ``band_name`` values, matching the basis used for openness
    (``discogs_releases`` or ``bandcamp_items``). Various-artists placeholders are excluded.
    Name and country fall back to the enriched Bandcamp profile; a tracked label without
    fan items uses its tracked Bandcamp account.
    """
    account = _main_account(items) or (tracked.account if tracked else None)
    profile = profiles.get(account) if account else None
    discogs_name = most_common(Counter(clean_label_name(r.label) for r in releases))
    unique_items = {item.item_url: item for item in items}
    if releases:
        distinct_artists = len(_distinct_artists(r.artist for r in releases))
    else:
        distinct_artists = len(_distinct_artists(i.band_name for i in unique_items.values()))
    years = [r.year for r in releases if r.year is not None]
    country = most_common(
        Counter(r.country for r in releases if r.country and not is_non_country(r.country))
    ) or (country_from_location(profile.location) if profile else None)
    display_name = (
        discogs_name
        or (profile.name if profile else None)
        or _bandcamp_display_name(unique_items.values(), account)
    )
    return LabelSignals(
        key=key,
        display_name=display_name,
        bandcamp_account=account,
        discogs_name=discogs_name,
        fan_overlap=len({item.username for item in items}),
        bandcamp_items=len(unique_items),
        scene_releases=sum(is_scene_release(r, scene) for r in releases),
        discogs_releases=len(releases),
        distinct_artists=distinct_artists,
        last_year=max(years, default=None),
        country=country,
        region=regions.region_of(country),
        already_released=already_released,
        tracked=tracked is not None,
        sources=tuple(
            source
            for source, present in ((SOURCE_BANDCAMP, items), (SOURCE_DISCOGS, releases))
            if present
        ),
    )


def is_scene_release(release: DiscogsRelease, scene: DiscogsConfig) -> bool:
    """True when the release is in a configured year and has a configured style."""
    return release.year in scene.years and not set(release.styles).isdisjoint(scene.styles)


def _main_account(items: Sequence[BandcampItem]) -> str | None:
    """The account owned by the most distinct fans (several accounts can share one key)."""
    fans_per_account: dict[str, set[str]] = defaultdict(set)
    for item in items:
        fans_per_account[item.account].add(item.username)
    return most_common(Counter({a: len(fans) for a, fans in fans_per_account.items()}))


def _bandcamp_display_name(items: Iterable[BandcampItem], account: str | None) -> str:
    """Use the dominant ``band_name`` (artist accounts), else the account (label accounts).

    On a label account ``band_name`` is usually the artist of each release, so no single
    name dominates and the account name is the better label name.
    """
    names = Counter(item.band_name for item in items if item.band_name)
    name = most_common(names)
    if name is not None and names[name] >= DOMINANT_BAND_NAME_SHARE * sum(names.values()):
        return name
    return account or ""


def _distinct_artists(artists: Iterable[str | None]) -> set[str]:
    return {
        artist.casefold()
        for artist in artists
        if artist and artist.strip() and artist.casefold() not in VARIOUS_ARTISTS
    }


def most_common(counter: Mapping[str, int]) -> str | None:
    """Most frequent value; ties broken alphabetically so results are deterministic."""
    ranked = sorted(counter.items(), key=lambda pair: (-pair[1], pair[0]))
    return ranked[0][0] if ranked else None


def demo_contacts(groups: LabelGroups) -> dict[str, str]:
    """``{label key: emails from its Discogs page}`` (comma separated) for labels that have one."""
    contacts = {}
    for key, page in groups.discogs_labels.items():
        emails = extract_emails(page.contact_info)
        if emails:
            contacts[key] = ", ".join(emails)
    return contacts
