from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import requests

from label_scout.http_client import NetworkError, PoliteClient, cache_key

USER_AGENT = "LabelScout/0.1 +test"


@dataclass
class FakeResponse:
    status_code: int
    text: str = ""
    headers: dict[str, str] = field(default_factory=dict)


class FakeClock:
    """Time source whose sleep() advances the clock instead of blocking."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeSession:
    def __init__(self, responses: Iterable[FakeResponse | Exception]) -> None:
        self._responses = list(responses)
        self.sent: list[requests.PreparedRequest] = []

    def send(self, request: requests.PreparedRequest, **_kwargs: Any) -> FakeResponse:
        self.sent.append(request)
        outcome = self._responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def make_client(
    session: FakeSession, clock: FakeClock, cache_dir: Path | None = None, **kwargs: Any
) -> PoliteClient:
    return PoliteClient(
        USER_AGENT,
        session=session,
        cache_dir=cache_dir,
        clock=clock,
        wall_clock=clock,
        sleep=clock.sleep,
        **kwargs,
    )


def test_get_sends_user_agent_and_params() -> None:
    session = FakeSession([FakeResponse(200, '{"a": 1}')])
    response = make_client(session, FakeClock()).get(
        "https://api.example.com/search", params={"q": "minimal", "page": 2}
    )
    assert response.ok and response.json() == {"a": 1}
    sent = session.sent[0]
    assert sent.headers["User-Agent"] == USER_AGENT
    assert sent.url == "https://api.example.com/search?q=minimal&page=2"


def test_post_json_sends_json_body() -> None:
    session = FakeSession([FakeResponse(200, "{}")])
    make_client(session, FakeClock()).post_json("https://x.example/api", {"fan_id": 7})
    sent = session.sent[0]
    assert sent.method == "POST"
    assert json.loads(sent.body) == {"fan_id": 7}
    assert sent.headers["Content-Type"] == "application/json"


def test_rate_limit_is_applied_per_host() -> None:
    clock = FakeClock()
    session = FakeSession([FakeResponse(200)] * 3)
    client = make_client(session, clock, min_intervals={"a.example": 2.0}, default_min_interval=0)
    client.get("https://a.example/1")
    client.get("https://b.example/1")
    client.get("https://a.example/2")
    assert clock.sleeps == [pytest.approx(2.0)]


def test_rate_limit_covers_subdomains() -> None:
    clock = FakeClock()
    session = FakeSession([FakeResponse(200)] * 2)
    client = make_client(
        session, clock, min_intervals={"bandcamp.com": 2.0}, default_min_interval=0
    )
    client.get("https://organicsociety.bandcamp.com/album/x")
    client.get("https://bandcamp.com/somefan")
    assert clock.sleeps == [pytest.approx(2.0)]


def test_retries_on_429_honouring_retry_after() -> None:
    clock = FakeClock()
    session = FakeSession([FakeResponse(429, headers={"Retry-After": "7"}), FakeResponse(200)])
    response = make_client(session, clock, default_min_interval=0).get("https://a.example/")
    assert response.status_code == 200
    assert clock.sleeps == [7.0]


def test_exponential_backoff_on_5xx_and_connection_errors() -> None:
    clock = FakeClock()
    session = FakeSession(
        [FakeResponse(503), requests.ConnectionError("boom"), FakeResponse(502), FakeResponse(200)]
    )
    client = make_client(session, clock, default_min_interval=0, backoff_base_seconds=1.0)
    assert client.get("https://a.example/").ok
    assert clock.sleeps == [1.0, 2.0, 4.0]


def test_gives_up_after_max_retries() -> None:
    session = FakeSession([FakeResponse(500)] * 5)
    client = make_client(session, FakeClock(), default_min_interval=0, max_retries=4)
    with pytest.raises(NetworkError, match="HTTP 500"):
        client.get("https://a.example/")
    assert len(session.sent) == 5


def test_client_errors_are_returned_not_retried() -> None:
    session = FakeSession([FakeResponse(404, "nope")])
    response = make_client(session, FakeClock()).get("https://a.example/")
    assert response.status_code == 404 and not response.ok
    assert len(session.sent) == 1


def test_successful_responses_are_cached(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, "body")])
    client = make_client(session, FakeClock(), cache_dir=tmp_path)
    first = client.get("https://a.example/page")
    second = client.get("https://a.example/page")
    assert (first.from_cache, second.from_cache) == (False, True)
    assert second.text == "body"
    assert len(session.sent) == 1


def test_cache_key_depends_on_body(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, "one"), FakeResponse(200, "two")])
    client = make_client(session, FakeClock(), cache_dir=tmp_path)
    assert client.post_json("https://a.example/api", {"page": 1}).text == "one"
    assert client.post_json("https://a.example/api", {"page": 2}).text == "two"
    assert cache_key("GET", "u", None) != cache_key("GET", "u", b"x")


def test_expired_cache_is_refetched(tmp_path: Path) -> None:
    clock = FakeClock()
    session = FakeSession([FakeResponse(200, "old"), FakeResponse(200, "new")])
    client = make_client(session, clock, cache_dir=tmp_path, cache_ttl_seconds=60)
    client.get("https://a.example/")
    clock.now += 61
    assert client.get("https://a.example/").text == "new"


def test_no_cache_skips_reading_but_refreshes(tmp_path: Path) -> None:
    make_client(FakeSession([FakeResponse(200, "old")]), FakeClock(), cache_dir=tmp_path).get(
        "https://a.example/"
    )
    fresh = FakeSession([FakeResponse(200, "new")])
    no_cache = make_client(fresh, FakeClock(), cache_dir=tmp_path, use_cache=False)
    assert no_cache.get("https://a.example/").text == "new"
    cached = make_client(FakeSession([]), FakeClock(), cache_dir=tmp_path)
    assert cached.get("https://a.example/").text == "new"


def test_errors_are_not_cached(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(404), FakeResponse(200, "ok")])
    client = make_client(session, FakeClock(), cache_dir=tmp_path)
    client.get("https://a.example/")
    assert client.get("https://a.example/").text == "ok"


def test_corrupt_cache_entry_is_ignored(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, "first"), FakeResponse(200, "second")])
    client = make_client(session, FakeClock(), cache_dir=tmp_path)
    client.get("https://a.example/")
    for path in tmp_path.iterdir():
        path.write_text("{not json", encoding="utf-8")
    assert client.get("https://a.example/").text == "second"


@pytest.mark.parametrize(
    "error",
    [
        requests.TooManyRedirects("loop"),
        requests.exceptions.InvalidURL("bad"),
        requests.RequestException(),
    ],
)
def test_other_request_errors_become_network_errors_without_retry(error: Exception) -> None:
    session = FakeSession([error])
    with pytest.raises(NetworkError):
        make_client(session, FakeClock()).get("https://a.example/")
    assert len(session.sent) == 1
