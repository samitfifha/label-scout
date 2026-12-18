from __future__ import annotations

import doctest

import pytest

from label_scout import normalize
from label_scout.normalize import bandcamp_account, label_key


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Organic Society (2)", "organicsociety"),
        ("organicsociety", "organicsociety"),
        ("Cocoon Recordings", "cocoon"),
        ("Mëlodie Records", "melodie"),
        ("Nihil Sine Musica", "nihilsinemusica"),
        ("Fantastic Rec Digital Music", "fantastic"),
        ("Pressure Traxx (12)", "pressuretraxx"),
        ("  Ostgut-Ton  ", "ostgutton"),
        ("Петров", "петров"),
        ("نغم Records", "نغم"),
        ("\uff26\uff55\uff4c\uff4c Width", "fullwidth"),  # full-width letters
    ],
)
def test_label_key(name: str, expected: str) -> None:
    assert label_key(name) == expected


@pytest.mark.parametrize("name", ["Music", "Records", "Rec Music"])
def test_label_key_keeps_at_least_three_characters(name: str) -> None:
    assert len(label_key(name)) >= 3


def test_non_latin_labels_keep_distinct_keys() -> None:
    assert label_key("Петров") != label_key("نغم") != ""


def test_label_key_merges_bandcamp_and_discogs_spellings() -> None:
    assert label_key("organicsociety") == label_key("Organic Society (2)")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://organicsociety.bandcamp.com/album/enter-the-gisco-nsm006", "organicsociety"),
        ("https://OrganicSociety.Bandcamp.com", "organicsociety"),
        ("http://some-label.bandcamp.com/track/x?from=search", "some-label"),
        ("https://www.bandcamp.com/foo", None),
        ("https://bandcamp.com/somefan?from=fanthanks", None),
        ("https://a.b.bandcamp.com/album/x", None),
        ("https://example.com/album/x", None),
        ("https://notbandcamp.com", None),
        ("not a url", None),
        ("", None),
    ],
)
def test_bandcamp_account(url: str, expected: str | None) -> None:
    assert bandcamp_account(url) == expected


def test_doctests() -> None:
    result = doctest.testmod(normalize)
    assert result.attempted > 0
    assert result.failed == 0


@pytest.mark.parametrize(
    ("name", "numbered"), [("Resonance (5)", True), ("Resonance", False), ("Act (II)", False)]
)
def test_is_numbered_variant(name: str, numbered: bool) -> None:
    assert normalize.is_numbered_variant(name) is numbered
