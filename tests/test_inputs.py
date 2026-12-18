from __future__ import annotations

import doctest

import pytest

from label_scout import inputs
from label_scout.inputs import (
    SEED_RELEASES,
    TRACKED_LABELS,
    InputLink,
    Inputs,
    InputsError,
    add_link,
    dump_inputs,
    label_target,
    parse_inputs,
    remove_link,
)

SEED = "https://organicsociety.bandcamp.com/album/enter-the-gisco-nsm006"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (SEED, SEED),
        ("http://lbl.bandcamp.com/track/x/?from=search", "https://lbl.bandcamp.com/track/x"),
        ("https://uttu.club/album/the-spirit", "https://uttu.club/album/the-spirit"),
    ],
)
def test_seed_urls_are_normalised(url: str, expected: str) -> None:
    assert inputs.validate_link(SEED_RELEASES, url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "organicsociety.bandcamp.com/album/x",  # no scheme
        "https://organicsociety.bandcamp.com/music",  # not a release
        "https://organicsociety.bandcamp.com/album/",
        "ftp://lbl.bandcamp.com/album/x",
        "",
    ],
)
def test_invalid_seed_urls(url: str) -> None:
    with pytest.raises(InputsError):
        inputs.validate_link(SEED_RELEASES, url)


@pytest.mark.parametrize(
    ("url", "kind", "canonical", "account", "discogs_id"),
    [
        (
            "https://welterrecords.bandcamp.com/",
            "bandcamp",
            "https://welterrecords.bandcamp.com/music",
            "welterrecords",
            None,
        ),
        (
            "https://WelterRecords.bandcamp.com/album/a?x=1",
            "bandcamp",
            "https://welterrecords.bandcamp.com/album/a",
            "welterrecords",
            None,
        ),
        (
            "https://www.discogs.com/label/1232548-Welter-Records",
            "discogs",
            "https://www.discogs.com/label/1232548",
            None,
            1232548,
        ),
        (
            "https://discogs.com/fr/label/42",
            "discogs",
            "https://www.discogs.com/label/42",
            None,
            42,
        ),
    ],
)
def test_label_target(
    url: str, kind: str, canonical: str, account: str | None, discogs_id: int | None
) -> None:
    target = label_target(url)
    assert (target.kind, target.url, target.account, target.discogs_id) == (
        kind,
        canonical,
        account,
        discogs_id,
    )


@pytest.mark.parametrize(
    "url",
    ["https://bandcamp.com/somefan", "https://www.discogs.com/artist/1-X", "https://example.com"],
)
def test_invalid_label_urls(url: str) -> None:
    with pytest.raises(InputsError):
        label_target(url)


def test_add_remove_and_round_trip() -> None:
    state = add_link(Inputs(), SEED_RELEASES, InputLink(SEED + "?from=x", "my EP", "2026-10-25"))
    state = add_link(state, TRACKED_LABELS, InputLink("https://www.discogs.com/label/7-X"))
    assert state.seed_releases == (InputLink(SEED, "my EP", "2026-10-25"),)
    assert parse_inputs(dump_inputs(state)) == state
    assert remove_link(state, SEED_RELEASES, SEED).seed_releases == ()


def test_duplicates_are_refused() -> None:
    state = add_link(Inputs(), SEED_RELEASES, InputLink(SEED))
    with pytest.raises(InputsError, match="already"):
        add_link(state, SEED_RELEASES, InputLink(SEED + "/"))


@pytest.mark.parametrize("text", [None, "", "# only a comment\n"])
def test_empty_inputs(text: str | None) -> None:
    assert parse_inputs(text) == Inputs()


@pytest.mark.parametrize(
    "text",
    ["[1, 2]", "seed_releases: nope", "seed_releases:\n  - note: no url", "a: [unclosed"],
)
def test_invalid_inputs_file(text: str) -> None:
    with pytest.raises(InputsError):
        parse_inputs(text)


def test_doctests() -> None:
    result = doctest.testmod(inputs)
    assert result.attempted > 0 and result.failed == 0
