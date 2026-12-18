from __future__ import annotations

import doctest
from pathlib import Path

from label_scout import pitch
from label_scout.aggregate import aggregate, group_by_label
from label_scout.config import load_config
from label_scout.models import BandcampItem, DiscogsRelease
from label_scout.pitch import DEFAULT_TEMPLATE, pitch_context, render_pitch

CONFIG = load_config(Path(__file__).resolve().parents[1] / "config.yaml")


def release(
    rid: int, year: int, title: str, styles: tuple[str, ...] = ("Minimal",)
) -> DiscogsRelease:
    return DiscogsRelease(rid, "Welter Records", "Raresh", title, year, "Romania", styles)


def test_default_template_for_a_label() -> None:
    releases = [
        release(1, 2024, "Old"),
        release(2, 2025, "New"),
        release(3, 2026, "Techno", ("Techno",)),
    ]
    items = [BandcampItem("f1", "https://welterrecords.bandcamp.com/album/a", "welterrecords")]
    groups = group_by_label(items, releases, CONFIG)
    [signals] = aggregate(items, releases, CONFIG)
    result = render_pitch(DEFAULT_TEMPLATE, pitch_context(signals, groups, CONFIG))
    assert result.subject == "Demo for Welter Records - Gisco"
    assert "Raresh - New (2025)" in result.body  # latest release in the scene window
    assert "a producer from Tunis" in result.body
    assert "Spotify: https://open.spotify.com/artist/" in result.body
    assert "${" not in result.body


def test_example_release_falls_back_to_most_shared_bandcamp_item() -> None:
    items = [
        BandcampItem("f1", "https://lbl.bandcamp.com/album/a", "lbl", "Artist A", "Album A"),
        BandcampItem("f1", "https://lbl.bandcamp.com/album/b", "lbl", "Artist B", "Album B"),
        BandcampItem("f2", "https://lbl.bandcamp.com/album/b", "lbl", "Artist B", "Album B"),
    ]
    groups = group_by_label(items, [], CONFIG)
    assert pitch.example_release("lbl", groups, CONFIG) == "Artist B - Album B"
    assert pitch.example_release("unknown", groups, CONFIG) == "your recent releases"


def test_template_without_subject() -> None:
    assert render_pitch("Hello ${label}", {"label": "X"}) == pitch.Pitch("", "Hello X")


def test_doctests() -> None:
    result = doctest.testmod(pitch)
    assert result.attempted > 0 and result.failed == 0


def test_example_release_drops_discogs_duplicate_suffix() -> None:
    releases = [DiscogsRelease(1, "Lbl", "S.A.M. (5)", "EP", 2026, None, ("Minimal",))]
    groups = group_by_label([], releases, CONFIG)
    assert pitch.example_release("lbl", groups, CONFIG) == "S.A.M. - EP (2026)"
