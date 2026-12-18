from __future__ import annotations

import doctest
from pathlib import Path

import pytest

from label_scout import seed_check
from label_scout.seed_check import check_tags, parse_release_tags

FIXTURES = Path(__file__).parent / "fixtures"
KEYWORDS = ("Minimal", "Deep House", "Tech House", "House", "rominimal", "microhouse")


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ("bandcamp_release.html", ("electronic", "house", "tech house", "breakbeat")),
        ("bandcamp_label_release.html", ("electronic", "deep house", "deep minimal")),
    ],
)
def test_parse_release_tags_from_real_pages(fixture: str, expected: tuple[str, ...]) -> None:
    tags = parse_release_tags((FIXTURES / fixture).read_text(encoding="utf-8"))
    assert tags[: len(expected)] == expected
    assert check_tags(tags, KEYWORDS).ok


def test_json_ld_fallback() -> None:
    html = '<script type="application/ld+json">{"keywords": ["Techno", "techno", "Dub"]}</script>'
    assert parse_release_tags(html) == ("Techno", "Dub")


def test_page_without_tags_is_not_blocked() -> None:
    assert check_tags(parse_release_tags("<html></html>"), KEYWORDS).ok


def test_doctests() -> None:
    result = doctest.testmod(seed_check)
    assert result.attempted > 0 and result.failed == 0
