from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from label_scout import storage
from label_scout.collectors import bandcamp
from label_scout.config import BandcampConfig
from label_scout.http_client import HttpResponse, NetworkError

FIXTURES = Path(__file__).parent / "fixtures"
SEED_URL = "https://organicsociety.bandcamp.com/album/enter-the-gisco-nsm006"
FAN = "supporter01"
FAN_ID = 12548968


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def release_html() -> str:
    return fixture_text("bandcamp_release.html")


@pytest.fixture(scope="module")
def fan_html() -> str:
    return fixture_text("bandcamp_fan.html")


@pytest.fixture(scope="module")
def collection_json() -> dict[str, Any]:
    return json.loads(fixture_text("bandcamp_collection_items.json"))


# --- parsers (real fixtures) ---------------------------------------------------------------


def test_parse_supporters(release_html: str) -> None:
    supporters = bandcamp.parse_supporters(release_html)
    assert len(supporters) == 21
    assert len(set(supporters)) == 21
    assert {FAN, "supporter82", "supporter100"} <= set(supporters)


def test_parse_supporters_ignores_other_links() -> None:
    html = """
        <a href="https://bandcamp.com/fan1?from=fanthanks">a</a>
        <a href="https://bandcamp.com/fan1?from=fanthanks">dup</a>
        <a href="https://evil.example/fan2?from=fanthanks">other host</a>
        <a href="https://bandcamp.com/fan3">no marker</a>
    """
    assert bandcamp.parse_supporters(html) == ["fan1"]


def test_parse_fan_page(fan_html: str) -> None:
    page = bandcamp.parse_fan_page(fan_html, FAN)
    assert page is not None
    assert page.fan_id == FAN_ID
    assert page.item_count == 163
    assert page.last_token == "1790717487:1625473069:a::"
    assert len(page.items) == 20
    first = page.items[0]
    assert first.username == FAN
    assert first.account == "organicsociety"
    assert first.band_name == "Organic Society"
    assert first.item_type == "album"


@pytest.mark.parametrize(
    "html",
    [
        "<html><body>no pagedata</body></html>",
        '<div id="pagedata" data-blob="{not json"></div>',
        '<div id="pagedata"></div>',
    ],
)
def test_parse_fan_page_without_blob_returns_none(html: str) -> None:
    assert bandcamp.parse_fan_page(html, FAN) is None


def test_parse_collection_page(collection_json: dict[str, Any]) -> None:
    page = bandcamp.parse_collection_page(collection_json, FAN)
    assert len(page.items) == 100
    assert page.more_available is True
    assert page.last_token == "1772903159:2170786718:p::"  # last item, not top-level token


def test_collection_page_falls_back_to_top_level_token() -> None:
    page = bandcamp.parse_collection_page(
        {"items": [{"item_url": "https://a.bandcamp.com/album/x"}], "last_token": "T"}, FAN
    )
    assert page.last_token == "T"


def test_empty_collection_page_has_no_more() -> None:
    page = bandcamp.parse_collection_page({"items": [], "more_available": True}, FAN)
    assert page.more_available is False


def test_custom_domain_items_use_url_hints(collection_json: dict[str, Any]) -> None:
    page = bandcamp.parse_collection_page(collection_json, FAN)
    by_url = {item.item_url: item for item in page.items}
    assert by_url["https://uttu.club/track/return-2-the-source-2"].account == "unknowntotheunknown"


@pytest.mark.parametrize(
    ("raw", "account"),
    [
        ({"item_url": "https://lbl.bandcamp.com/album/x"}, "lbl"),
        ({"item_url": "https://lbl.com/album/x", "url_hints": {"subdomain": "Lbl"}}, "lbl"),
        ({"item_url": "https://lbl.com/album/x", "url_hints": None}, None),
        ({"item_url": "https://lbl.com/album/x"}, None),
    ],
)
def test_item_account(raw: dict[str, Any], account: str | None) -> None:
    assert bandcamp.item_account(raw) == account


@pytest.mark.parametrize("raw", [None, "junk", {}, {"item_url": ""}, {"item_url": 42}])
def test_parse_item_skips_bad_entries(raw: Any) -> None:
    assert bandcamp.parse_item(raw, FAN) is None


def test_parse_collection_page_tolerates_bad_payload() -> None:
    page = bandcamp.parse_collection_page({"items": "oops"}, FAN)
    assert page.items == () and not page.more_available and page.last_token is None


# --- collector (fake client, no network) ---------------------------------------------------


class FakeClient:
    """Serves canned responses by URL; POST responses are served in order."""

    def __init__(
        self,
        pages: dict[str, HttpResponse | Exception],
        posts: list[HttpResponse | Exception] | None = None,
    ) -> None:
        self.pages = pages
        self.posts = list(posts or [])
        self.post_payloads: list[Any] = []

    def get(self, url: str, **_kwargs: Any) -> HttpResponse:
        return self._serve(self.pages.get(url, HttpResponse(url, 404, "")))

    def post_json(self, url: str, payload: Any, **_kwargs: Any) -> HttpResponse:
        self.post_payloads.append(payload)
        return self._serve(self.posts.pop(0))

    @staticmethod
    def _serve(outcome: HttpResponse | Exception) -> HttpResponse:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def ok(text: str, url: str = "") -> HttpResponse:
    return HttpResponse(url, 200, text)


def settings(**overrides: Any) -> BandcampConfig:
    values: dict[str, Any] = {
        "seed_releases": (SEED_URL,),
        "extra_fans": (),
        "max_items_per_fan": 300,
        "min_seconds_between_requests": 0.0,
    }
    return BandcampConfig(**(values | overrides))


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = storage.connect(tmp_path / "db.sqlite")
    yield conn
    conn.close()


def fan_url(username: str) -> str:
    return bandcamp.FAN_PAGE_URL.format(username=username)


def test_fetch_fan_paginates_until_max_items(
    fan_html: str, collection_json: dict[str, Any]
) -> None:
    client = FakeClient({fan_url(FAN): ok(fan_html)}, posts=[ok(json.dumps(collection_json))])
    fan, items = bandcamp.fetch_fan(client, FAN, SEED_URL, max_items=50)  # type: ignore[arg-type]
    assert fan.status == bandcamp.STATUS_OK and fan.fan_id == FAN_ID
    assert len(items) == 50
    assert client.post_payloads == [
        {"fan_id": FAN_ID, "older_than_token": "1790717487:1625473069:a::", "count": 100}
    ]


def test_fetch_fan_follows_tokens_until_no_more(
    fan_html: str, collection_json: dict[str, Any]
) -> None:
    last_page = collection_json | {"more_available": False}
    client = FakeClient(
        {fan_url(FAN): ok(fan_html)},
        posts=[ok(json.dumps(collection_json)), ok(json.dumps(last_page))],
    )
    _fan, items = bandcamp.fetch_fan(client, FAN, SEED_URL, max_items=1000)  # type: ignore[arg-type]
    assert len(client.post_payloads) == 2
    assert client.post_payloads[1]["older_than_token"] == "1772903159:2170786718:p::"
    assert len(items) == len({item.item_url for item in items}) == 120


def test_fetch_fan_keeps_first_page_when_pagination_fails(fan_html: str) -> None:
    client = FakeClient({fan_url(FAN): ok(fan_html)}, posts=[NetworkError("down")])
    fan, items = bandcamp.fetch_fan(client, FAN, SEED_URL, max_items=300)  # type: ignore[arg-type]
    assert fan.status == bandcamp.STATUS_OK
    assert len(items) == 20


def test_fetch_fan_private_collection() -> None:
    blob = json.dumps({"fan_data": {"fan_id": 1}, "item_cache": {"collection": {}}})
    html = f"<div id=\"pagedata\" data-blob='{blob}'></div>"
    client = FakeClient({fan_url("shy"): ok(html)})
    fan, items = bandcamp.fetch_fan(client, "shy", SEED_URL, max_items=300)  # type: ignore[arg-type]
    assert (fan.status, fan.fan_id, items) == (bandcamp.STATUS_PRIVATE, 1, ())


@pytest.mark.parametrize("outcome", [HttpResponse("", 404, ""), NetworkError("down")])
def test_fetch_fan_errors(outcome: HttpResponse | Exception) -> None:
    client = FakeClient({fan_url("gone"): outcome})
    fan, items = bandcamp.fetch_fan(client, "gone", SEED_URL, max_items=300)  # type: ignore[arg-type]
    assert (fan.status, items) == (bandcamp.STATUS_ERROR, ())


def test_collect_stores_fans_and_items(
    release_html: str, fan_html: str, connection: sqlite3.Connection
) -> None:
    single_page = fan_html.replace("&quot;item_count&quot;:163", "&quot;item_count&quot;:20")
    pages: dict[str, HttpResponse | Exception] = {
        SEED_URL: ok(release_html),
        fan_url(FAN): ok(single_page),
        fan_url("manualfan"): NetworkError("down"),
    }
    client = FakeClient(pages)
    run = bandcamp.collect(
        client,  # type: ignore[arg-type]
        connection,
        settings(extra_fans=("manualfan", FAN)),
    )
    assert run.fans_total == 22  # 21 supporters + 1 new manual fan
    assert run.fans_ok == 1 and run.items == 20
    assert run.fans_error == 21  # other supporters answer 404 in this fake
    sources = dict(connection.execute("SELECT username, source_url FROM bandcamp_fans"))
    assert sources[FAN] == SEED_URL
    assert sources["manualfan"] == bandcamp.MANUAL_SOURCE
    assert storage.table_counts(connection)["bandcamp_items"] == 20


def test_collect_respects_limit_fans(release_html: str, connection: sqlite3.Connection) -> None:
    client = FakeClient({SEED_URL: ok(release_html)})
    with pytest.raises(NetworkError, match="every"):
        bandcamp.collect(client, connection, settings(), limit_fans=3)  # type: ignore[arg-type]
    assert storage.table_counts(connection)["bandcamp_fans"] == 3


def test_collect_without_reachable_seed_raises(connection: sqlite3.Connection) -> None:
    client = FakeClient({SEED_URL: NetworkError("down")})
    with pytest.raises(NetworkError, match="no Bandcamp fans"):
        bandcamp.collect(client, connection, settings())  # type: ignore[arg-type]
