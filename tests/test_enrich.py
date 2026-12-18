from __future__ import annotations

import doctest
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from label_scout import storage
from label_scout.collectors import bandcamp, discogs, enrich
from label_scout.config import Config, load_config
from label_scout.http_client import HttpResponse, NetworkError
from label_scout.models import BandcampAccount, BandcampFan, BandcampItem, DiscogsRelease

FIXTURES = Path(__file__).parent / "fixtures"
PROJECT_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
WELTER_PAGE = "https://welterrecords.bandcamp.com/album/x"
WELTER_HTML = """
<meta property="og:site_name" content="Welter Records">
<script type="application/ld+json">
{"publisher": {"name": "Welter Records", "foundingLocation": {"name": "Bucharest, Romania"}}}
</script>
"""


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def config() -> Config:
    return load_config(PROJECT_CONFIG)


# --- parsers (real fixtures) ---------------------------------------------------------------


def test_parse_account_profile_from_real_release_page() -> None:
    profile = bandcamp.parse_account_profile(
        fixture_text("bandcamp_label_release.html"), "pulsromania"
    )
    assert profile == BandcampAccount("pulsromania", "Puls Romania", "Romania")


def test_parse_account_profile_from_label_music_page() -> None:
    profile = bandcamp.parse_account_profile(
        fixture_text("bandcamp_label_music.html"), "welterrecords"
    )
    assert profile == BandcampAccount("welterrecords", "Welter Records", "Romania")


@pytest.mark.parametrize(
    ("html", "name"),
    [
        ('<meta property="og:site_name" content="Only Meta">', "Only Meta"),
        ('<script type="application/ld+json">{not json</script>', None),
        ("<html></html>", None),
    ],
)
def test_parse_account_profile_fallbacks(html: str, name: str | None) -> None:
    profile = bandcamp.parse_account_profile(html, "acct")
    assert (profile.name, profile.location) == (name, None)


def test_parse_label_search() -> None:
    hits = discogs.parse_label_search(json.loads(fixture_text("discogs_label_search.json")))
    assert hits[:2] == [
        discogs.LabelHit("Welter Records", 1232548),
        discogs.LabelHit("Welterweight Records", 220760),
    ]


def test_parse_label_search_tolerates_bad_payload() -> None:
    hits = discogs.parse_label_search({"results": [None, {"title": ""}, {"title": "X"}]})
    assert hits == [discogs.LabelHit("X", None)]


def test_parse_label_page() -> None:
    page = discogs.parse_label(json.loads(fixture_text("discogs_label.json")), 1232548)
    assert page is not None
    assert (page.name, page.contact_info) == ("Welter Records", "welterecords@gmail.com")
    assert "https://soundcloud.com/welterecords" in page.urls
    assert discogs.parse_label({"id": 1}, 1) is None


# --- fake client ---------------------------------------------------------------------------


class FakeClient:
    """Bandcamp pages by URL; Discogs searches by ``type`` parameter."""

    def __init__(
        self,
        pages: dict[str, HttpResponse | Exception],
        searches: dict[str, HttpResponse | Exception] | None = None,
    ) -> None:
        self.pages = pages
        self.searches = searches or {}
        self.search_params: list[dict[str, Any]] = []

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        if url == discogs.SEARCH_URL:
            assert params is not None
            self.search_params.append(params)
            outcome = self.searches[params["type"]]
        else:
            outcome = self.pages.get(url, HttpResponse(url, 404, ""))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def ok(text: str) -> HttpResponse:
    return HttpResponse("", 200, text)


def discogs_searches() -> dict[str, HttpResponse | Exception]:
    return {
        "label": ok(fixture_text("discogs_label_search.json")),
        "release": ok(fixture_text("discogs_label_releases.json")),
    }


def test_find_label_candidates_require_matching_key() -> None:
    client = FakeClient({}, discogs_searches())
    find = discogs.find_label_candidates
    hits = find(client, "Welter", {"welter"}, {})  # type: ignore[arg-type]
    assert [hit.name for hit in hits] == ["Welter Records"]
    assert find(client, "Welter", {"nothing"}, {}) == []  # type: ignore[arg-type]


# --- matching rules (Welter Records' fixture releases are all from Romania) ---------------


def match(
    name: str, location: str | None, searches: dict[str, HttpResponse | Exception] | None = None
) -> str | None:
    client = FakeClient({}, searches or discogs_searches())
    profile = BandcampAccount("acct", name, location)
    match = enrich.match_discogs(client, profile, CONFIG, {})  # type: ignore[arg-type]
    return match.profile.discogs_label


CONFIG = load_config(PROJECT_CONFIG)


@pytest.mark.parametrize(
    ("name", "location", "expected"),
    [
        ("Welter Records", None, "Welter Records"),  # exact name: no country needed
        ("welter-records", "Paris, France", "Welter Records"),  # punctuation only differs
        ("Welter", "Bucharest, Romania", "Welter Records"),  # loose, confirmed by country
        ("Welter", "Paris, France", None),  # loose, other country
        ("Welter", None, None),  # loose, nothing to confirm with
    ],
)
def test_match_rules(name: str, location: str | None, expected: str | None) -> None:
    assert match(name, location) == expected


def test_numbered_duplicate_needs_country_confirmation() -> None:
    searches = discogs_searches()
    searches["label"] = ok(json.dumps({"results": [{"title": "Welter Records (2)"}]}))
    releases = json.loads(fixture_text("discogs_label_releases.json"))
    for release in releases["results"]:
        release["label"] = ["Welter Records (2)"]
    searches["release"] = ok(json.dumps(releases))
    assert match("Welter Records", None, searches) is None
    assert match("Welter Records", "Bucharest, Romania", searches) == "Welter Records (2)"


def test_exact_candidate_is_tried_first() -> None:
    searches = discogs_searches()
    titles = [{"title": "Welter Records (2)"}, {"title": "Welter Records"}]
    searches["label"] = ok(json.dumps({"results": titles}))
    client = FakeClient({}, searches)
    profile = BandcampAccount("acct", "Welter Records", None)
    enrich.match_discogs(client, profile, CONFIG, {})  # type: ignore[arg-type]
    release_searches = [p["label"] for p in client.search_params if p["type"] == "release"]
    assert release_searches == ["Welter Records"]


# --- collector -----------------------------------------------------------------------------


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = storage.connect(tmp_path / "db.sqlite")
    for fan in ("f1", "f2"):
        storage.upsert_fan(conn, BandcampFan(fan, None, "seed", "ok"))
    storage.upsert_items(
        conn,
        [
            BandcampItem("f1", WELTER_PAGE, "welterrecords"),
            BandcampItem("f2", WELTER_PAGE, "welterrecords"),
            BandcampItem("f1", "https://solo.bandcamp.com/album/y", "solo"),
        ],
    )
    yield conn
    conn.close()


def test_enrichment_candidates_prefer_bandcamp_urls(connection: sqlite3.Connection) -> None:
    storage.upsert_items(
        connection,
        [
            BandcampItem("f1", "https://aaa.club/album/a", "custom"),
            BandcampItem("f2", "https://custom.bandcamp.com/album/b", "custom"),
        ],
    )
    candidates = dict(storage.enrichment_candidates(connection, 2))
    assert candidates["custom"] == "https://custom.bandcamp.com/album/b"


def test_doctests() -> None:
    result = doctest.testmod(enrich)
    assert result.attempted > 0 and result.failed == 0


def test_enrichment_candidates(connection: sqlite3.Connection) -> None:
    assert storage.enrichment_candidates(connection, 2) == [("welterrecords", WELTER_PAGE)]
    assert len(storage.enrichment_candidates(connection, 1)) == 2


def test_collect_stores_profile_match_and_releases(
    connection: sqlite3.Connection, config: Config
) -> None:
    pages = {
        WELTER_PAGE: ok(WELTER_HTML),
        discogs.LABEL_URL.format(label_id=1232548): ok(fixture_text("discogs_label.json")),
    }
    client = FakeClient(pages, discogs_searches())
    run = enrich.collect(client, connection, config, token=None)  # type: ignore[arg-type]
    assert (run.accounts, run.profiles, run.discogs_matches, run.failures) == (1, 1, 1, 0)
    [page] = storage.load_discogs_labels(connection)
    assert page.contact_info == "welterecords@gmail.com"
    assert run.releases == 88
    assert storage.load_accounts(connection) == [
        BandcampAccount("welterrecords", "Welter Records", "Bucharest, Romania", "Welter Records")
    ]
    assert storage.table_counts(connection)["discogs_releases"] == 88
    label_search, release_search = client.search_params
    assert label_search["q"] == "Welter Records"
    assert release_search["label"] == "Welter Records"


def test_collect_without_profile_skips_discogs(
    connection: sqlite3.Connection, config: Config
) -> None:
    client = FakeClient({WELTER_PAGE: HttpResponse("", 404, "")}, discogs_searches())
    run = enrich.collect(client, connection, config, token=None)  # type: ignore[arg-type]
    assert (run.profiles, run.discogs_matches) == (0, 0)
    assert client.search_params == []
    assert storage.load_accounts(connection) == [BandcampAccount("welterrecords")]


def test_collect_raises_when_every_candidate_fails(
    connection: sqlite3.Connection, config: Config
) -> None:
    client = FakeClient({WELTER_PAGE: NetworkError("down")})
    with pytest.raises(NetworkError, match="every enrichment candidate failed"):
        enrich.collect(client, connection, config, token=None)  # type: ignore[arg-type]


def test_label_without_own_releases_is_not_a_match(
    connection: sqlite3.Connection, config: Config
) -> None:
    searches = discogs_searches()
    searches["release"] = ok(json.dumps({"pagination": {"page": 1, "pages": 1}, "results": []}))
    client = FakeClient({WELTER_PAGE: ok(WELTER_HTML)}, searches)
    run = enrich.collect(client, connection, config, token=None)  # type: ignore[arg-type]
    assert (run.discogs_matches, run.releases) == (0, 0)
    assert storage.load_accounts(connection)[0].discogs_label is None


def release_in(country: str | None) -> DiscogsRelease:
    return DiscogsRelease(1, "Lbl", country=country)


@pytest.mark.parametrize(
    ("countries", "confirmed"),
    [
        (["UK", "UK", "US", "US"], True),  # 50%
        (["UK"] + ["Indonesia"] * 70, False),  # one stray release is not enough
        (["UK", "Worldwide", "Worldwide", None], True),  # non-countries are ignored
        (["Worldwide"], False),
        ([], False),
    ],
)
def test_country_confirmed(countries: list[str | None], confirmed: bool) -> None:
    releases = [release_in(country) for country in countries]
    assert enrich.country_confirmed("London, UK", releases) is confirmed


def test_country_confirmed_needs_a_location() -> None:
    assert enrich.country_confirmed(None, [release_in("UK")]) is False
