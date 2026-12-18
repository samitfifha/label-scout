from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

import pytest

from label_scout.aggregate import aggregate, demo_contacts, group_by_label
from label_scout.config import Config, load_config
from label_scout.models import (
    BandcampAccount,
    BandcampItem,
    DiscogsLabel,
    DiscogsRelease,
    LabelSignals,
)

PROJECT_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


@pytest.fixture(scope="module")
def config() -> Config:
    return load_config(PROJECT_CONFIG)


def item(fan: str, account: str, n: int = 1, band: str | None = None) -> BandcampItem:
    url = f"https://{account}.bandcamp.com/album/{n}"
    return BandcampItem(fan, url, account, band or f"Artist {n}", f"Title {n}", "album")


def release(
    rid: int, label: str, artist: str = "A", year: int = 2025, country: str | None = "Romania"
) -> DiscogsRelease:
    return DiscogsRelease(rid, label, artist, "T", year, country, ("Minimal",), None)


def by_key(signals: list[LabelSignals]) -> dict[str, LabelSignals]:
    return {s.key: s for s in signals}


def test_bandcamp_account_and_discogs_label_merge_by_key(config: Config) -> None:
    items = [item("f1", "organicsociety", 1), item("f2", "organicsociety", 1)]
    releases = [release(1, "Organic Society (2)"), release(2, "Organic Society", year=2026)]
    signals = by_key(aggregate(items, releases, config))
    assert list(signals) == ["organicsociety"]
    s = signals["organicsociety"]
    assert s.sources == ("bandcamp", "discogs")
    assert s.display_name == s.discogs_name == "Organic Society"
    assert s.bandcamp_account == "organicsociety"
    assert (s.fan_overlap, s.bandcamp_items, s.scene_releases) == (2, 1, 2)
    assert (s.last_year, s.country, s.region) == (2026, "Romania", "europe")
    assert s.already_released is True


def test_aliases_merge_mismatched_names(config: Config) -> None:
    aliased = replace(config, aliases=MappingProxyType({"nsm": "Nihil Sine Musica"}))
    signals = aggregate([item("f1", "nsm")], [release(1, "Nihil Sine Musica")], aliased)
    assert [s.sources for s in signals] == [("bandcamp", "discogs")]


def test_unmatched_labels_stay_separate(config: Config) -> None:
    signals = by_key(aggregate([item("f1", "welterrecords")], [release(1, "Kompakt")], config))
    assert signals["welter"].sources == ("bandcamp",)
    assert signals["welter"].region == "unknown"
    assert signals["welter"].last_year is None
    assert signals["kompakt"].sources == ("discogs",)
    assert signals["kompakt"].fan_overlap == 0


def test_fan_overlap_counts_distinct_fans_and_items(config: Config) -> None:
    items = [item("f1", "lbl", 1), item("f1", "lbl", 2), item("f2", "lbl", 1)]
    s = aggregate(items, [], config)[0]
    assert (s.fan_overlap, s.bandcamp_items) == (2, 2)


def test_distinct_artists_excludes_various(config: Config) -> None:
    releases = [
        release(1, "Lbl", "Alpha"),
        release(2, "Lbl", "alpha"),
        release(3, "Lbl", "Various"),
        release(4, "Lbl", "Various Artists"),
        release(5, "Lbl", "Beta"),
    ]
    assert aggregate([], releases, config)[0].distinct_artists == 2


def test_distinct_artists_falls_back_to_bandcamp_band_names(config: Config) -> None:
    items = [item("f1", "lbl", n, band=band) for n, band in enumerate(["X", "Y", "Y", "Various"])]
    assert aggregate(items, [], config)[0].distinct_artists == 2


def test_most_frequent_country_wins(config: Config) -> None:
    releases = [release(1, "Lbl", country="Tunisia"), release(2, "Lbl", country="Tunisia")]
    releases += [release(3, "Lbl", country="US"), release(4, "Lbl", country=None)]
    s = aggregate([], releases, config)[0]
    assert (s.country, s.region) == ("Tunisia", "mena")


@pytest.mark.parametrize(
    ("bands", "expected"),
    [
        (["Kolter", "Kolter", "Other"], "Kolter"),  # artist account: one name dominates
        (["A", "B", "C", "D"], "lbl"),  # label account: many artists, use the account
    ],
)
def test_bandcamp_display_name(config: Config, bands: list[str], expected: str) -> None:
    items = [item("f1", "lbl", n, band=band) for n, band in enumerate(bands)]
    assert aggregate(items, [], config)[0].display_name == expected


def test_main_account_is_the_one_with_most_fans(config: Config) -> None:
    items = [item("f1", "lblrecords"), item("f1", "lbl"), item("f2", "lbl")]
    signals = aggregate(items, [], config)
    assert len(signals) == 1
    assert signals[0].bandcamp_account == "lbl"


def test_empty_keys_are_dropped(config: Config) -> None:
    assert aggregate([], [release(1, "!!!")], config) == []


def test_enriched_discogs_match_merges_different_names(config: Config) -> None:
    accounts = [BandcampAccount("dinsubsol", "Dinsubsol", "Romania", "Zgirie Disc")]
    signals = aggregate([item("f1", "dinsubsol")], [release(1, "Zgirie Disc")], config, accounts)
    assert len(signals) == 1
    assert signals[0].sources == ("bandcamp", "discogs")
    assert signals[0].display_name == "Zgirie Disc"


def test_profile_fills_name_and_country_without_discogs(config: Config) -> None:
    accounts = [BandcampAccount("pulsromania", "Puls Romania", "Bucharest, Romania")]
    s = aggregate([item("f1", "pulsromania")], [], config, accounts)[0]
    assert (s.display_name, s.country, s.region) == ("Puls Romania", "Romania", "europe")


def test_scene_releases_only_count_target_years_and_styles(config: Config) -> None:
    releases = [
        release(1, "Lbl", year=2025),
        release(2, "Lbl", year=2018),
        DiscogsRelease(3, "Lbl", "B", "T", 2025, "Romania", ("Techno",), None),
    ]
    s = aggregate([], releases, config)[0]
    assert (s.scene_releases, s.discogs_releases, s.last_year) == (1, 3, 2025)


def test_worldwide_falls_back_to_bandcamp_location(config: Config) -> None:
    accounts = [BandcampAccount("lbl", "Lbl", "Skopje, North Macedonia")]
    releases = [release(1, "Lbl", country="Worldwide"), release(2, "Lbl", country="Worldwide")]
    s = aggregate([item("f1", "lbl")], releases, config, accounts)[0]
    assert (s.country, s.region) == ("North Macedonia", "europe")


def test_demo_contacts_from_discogs_pages(config: Config) -> None:
    pages = [
        DiscogsLabel(1, "Welter Records", "Demos: demo@welter.ro, info@welter.ro"),
        DiscogsLabel(2, "Pirka", "Skopje, North Macedonia"),  # no email
    ]
    groups = group_by_label([], [release(1, "Welter Records")], config, discogs_labels=pages)
    assert demo_contacts(groups) == {"welter": "demo@welter.ro, info@welter.ro"}
