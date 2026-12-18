from __future__ import annotations

import doctest
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from label_scout import storage
from label_scout.collectors import discogs
from label_scout.config import DiscogsConfig
from label_scout.http_client import HttpResponse, NetworkError

FIXTURES = Path(__file__).parent / "fixtures"
IGNORED = ("Not On Label", "Self-released", "White Label")


@pytest.fixture(scope="module")
def search_json() -> dict[str, Any]:
    return json.loads((FIXTURES / "discogs_search.json").read_text(encoding="utf-8"))


# --- parsers (real fixture) ----------------------------------------------------------------


def test_parse_search_page(search_json: dict[str, Any]) -> None:
    page = discogs.parse_search_page(search_json, IGNORED)
    assert (page.page, page.pages) == (1, 35)
    assert len(page.releases) == 97  # 100 results minus 3 "Not On Label" variants
    first = page.releases[0]
    assert first == discogs.DiscogsRelease(
        release_id=34311010,
        label="NYX Music",
        artist="Eli & Fur",
        title="Air",
        year=2025,
        country="UK",
        styles=("Minimal",),
        catno="NYXM025B",
    )


def test_unknown_country_becomes_none(search_json: dict[str, Any]) -> None:
    by_id = {r.release_id: r for r in discogs.parse_search_page(search_json).releases}
    assert by_id[34233763].country is None


def test_primary_label_is_first_of_repeated_list(search_json: dict[str, Any]) -> None:
    by_id = {r.release_id: r for r in discogs.parse_search_page(search_json).releases}
    assert by_id[35146087].label == "Nervous Records"


@pytest.mark.parametrize(
    ("label", "ignored"),
    [
        ("Not On Label", True),
        ("not on label (Gisco Self-released)", True),
        ("White Label", True),
        ("Notable", False),
        ("White Labelz", False),
    ],
)
def test_is_ignored_label(label: str, ignored: bool) -> None:
    assert discogs.is_ignored_label(label, IGNORED) is ignored


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "junk",
        {"label": ["X"]},
        {"id": 1},
        {"id": 1, "label": []},
        {"id": 1, "label": [None]},
        {"id": 1, "label": ["  "]},
        {"id": "abc", "label": ["X"]},
    ],
)
def test_parse_result_skips_bad_entries(raw: Any) -> None:
    assert discogs.parse_result(raw) is None


def test_parse_result_tolerates_missing_fields() -> None:
    release = discogs.parse_result({"id": "7", "label": ["Lbl"], "year": "n/a", "style": "x"})
    assert release == discogs.DiscogsRelease(release_id=7, label="Lbl")


def test_parse_search_page_tolerates_bad_payload() -> None:
    page = discogs.parse_search_page({"results": "oops"})
    assert (page.releases, page.page, page.pages) == ((), 1, 0)


def test_doctests() -> None:
    result = doctest.testmod(discogs)
    assert result.attempted > 0 and result.failed == 0


# --- collector (fake client, no network) ---------------------------------------------------


def results_page(ids: list[int], page: int, pages: int) -> str:
    results = [{"id": i, "label": [f"Label {i % 3}"], "title": f"A{i} - T{i}"} for i in ids]
    return json.dumps({"pagination": {"page": page, "pages": pages}, "results": results})


class FakeClient:
    """Answers searches from a ``{(style, year, page): response}`` table."""

    def __init__(self, table: dict[tuple[str, int, int], HttpResponse | Exception]) -> None:
        self.table = table
        self.calls: list[tuple[dict[str, Any], dict[str, str]]] = []

    def get(self, url: str, *, params: dict[str, Any], headers: dict[str, str]) -> HttpResponse:
        assert url == discogs.SEARCH_URL
        self.calls.append((params, headers))
        outcome = self.table[(params["style"], params["year"], params["page"])]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def ok(text: str) -> HttpResponse:
    return HttpResponse(discogs.SEARCH_URL, 200, text)


def settings(**overrides: Any) -> DiscogsConfig:
    values: dict[str, Any] = {
        "genre": "Electronic",
        "styles": ("Minimal", "Deep House"),
        "years": (2025,),
        "max_pages_per_query": 2,
        "min_seconds_between_requests": 0.0,
        "ignored_labels": IGNORED,
    }
    return DiscogsConfig(**(values | overrides))


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = storage.connect(tmp_path / "db.sqlite")
    yield conn
    conn.close()


def test_collect_deduplicates_and_caps_pages(connection: sqlite3.Connection) -> None:
    client = FakeClient(
        {
            ("Minimal", 2025, 1): ok(results_page([1, 2], page=1, pages=9)),
            ("Minimal", 2025, 2): ok(results_page([3], page=2, pages=9)),
            ("Deep House", 2025, 1): ok(results_page([2, 4], page=1, pages=1)),
        }
    )
    run = discogs.collect(client, connection, settings(), token="secret")  # type: ignore[arg-type]
    assert (run.queries, run.failed_queries, run.releases) == (2, 0, 4)
    assert storage.table_counts(connection)["discogs_releases"] == 4
    assert len(client.calls) == 3  # max_pages_per_query=2 stops Minimal before page 3
    params, headers = client.calls[0]
    assert params == {
        "type": "release",
        "genre": "Electronic",
        "style": "Minimal",
        "year": 2025,
        "per_page": 100,
        "page": 1,
    }
    assert headers == {"Authorization": "Discogs token=secret"}


def test_collect_without_token_sends_no_authorization(connection: sqlite3.Connection) -> None:
    client = FakeClient({("Minimal", 2025, 1): ok(results_page([1], page=1, pages=1))})
    discogs.collect(client, connection, settings(styles=("Minimal",)), token=None)  # type: ignore[arg-type]
    assert client.calls[0][1] == {}


def test_collect_continues_after_failed_query(connection: sqlite3.Connection) -> None:
    client = FakeClient(
        {
            ("Minimal", 2025, 1): HttpResponse(discogs.SEARCH_URL, 401, "bad token"),
            ("Deep House", 2025, 1): ok(results_page([5], page=1, pages=1)),
        }
    )
    run = discogs.collect(client, connection, settings(), token="bad")  # type: ignore[arg-type]
    assert (run.failed_queries, run.releases) == (1, 1)


def test_collect_raises_when_every_query_fails(connection: sqlite3.Connection) -> None:
    client = FakeClient(
        {
            ("Minimal", 2025, 1): NetworkError("down"),
            ("Deep House", 2025, 1): ok("not json"),
        }
    )
    with pytest.raises(NetworkError, match="every Discogs query failed"):
        discogs.collect(client, connection, settings(), token=None)  # type: ignore[arg-type]
