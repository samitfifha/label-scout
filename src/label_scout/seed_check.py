"""Check that a seed release is in the artist's sound before its supporters skew the ranking.

A seed's supporters count for every label, so a release from another scene (e.g. pure techno)
pulls the ranking towards that scene. Its Bandcamp tags are compared with the configured
styles and ``bandcamp.seed_keywords``: a tag matches when it contains one of them
("deep minimal" contains "minimal"). Pure functions; fetching is done by the caller.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass

from bs4 import BeautifulSoup

from label_scout.inputs import InputsError
from label_scout.normalize import compact_name


@dataclass(frozen=True)
class SeedCheck:
    """The release's tags and those matching the artist's styles."""

    tags: tuple[str, ...]
    matching: tuple[str, ...]

    @property
    def ok(self) -> bool:
        """True when at least one tag matches, or when the page has no tags to judge by."""
        return bool(self.matching) or not self.tags


class SeedGenreWarning(InputsError):
    """A seed whose tags match none of the artist's styles (saved only when confirmed)."""

    def __init__(self, check: SeedCheck) -> None:
        tags = ", ".join(check.tags) or "none"
        super().__init__(f"this release's tags match none of your styles (tags: {tags})")
        self.check = check


def parse_release_tags(html: str) -> tuple[str, ...]:
    """Tags of a Bandcamp release page (tag links, else the JSON-LD keywords)."""
    soup = BeautifulSoup(html, "html.parser")
    tags = [a.get_text(strip=True) for a in soup.select("a.tag")]
    if not tags:
        script = soup.find("script", type="application/ld+json")
        try:
            keywords = json.loads(script.string).get("keywords") if script and script.string else []
        except (ValueError, AttributeError):
            keywords = []
        tags = [k for k in keywords or [] if isinstance(k, str)]
    unique: dict[str, str] = {}
    for tag in tags:
        if tag.strip():
            unique.setdefault(tag.strip().casefold(), tag.strip())
    return tuple(unique.values())


def check_tags(tags: Iterable[str], keywords: Iterable[str]) -> SeedCheck:
    """Which tags contain one of ``keywords`` (case, accents and spaces ignored).

    >>> check_tags(["electronic", "minimal techno", "Romania"], ["Minimal", "Deep House"]).matching
    ('minimal techno',)
    >>> check_tags(["techno", "industrial"], ["Minimal"]).ok
    False
    """
    wanted = [compact_name(k) for k in keywords if compact_name(k)]
    tags = tuple(tags)
    matching = tuple(t for t in tags if any(w in compact_name(t) for w in wanted))
    return SeedCheck(tags, matching)
