"""Polite HTTP client: per-host rate limit, retries with backoff, disk cache."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_MAX_RETRIES = 4
DEFAULT_CACHE_TTL_SECONDS = 7 * 24 * 3600
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class NetworkError(RuntimeError):
    """Raised when a request still fails after all retries."""


class Session(Protocol):
    """The subset of :class:`requests.Session` used by the client (eases testing)."""

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response: ...


@dataclass(frozen=True)
class HttpResponse:
    """A completed HTTP response, either fresh or read from the disk cache."""

    url: str
    status_code: int
    text: str
    from_cache: bool = False

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self) -> Any:
        """Decode the body as JSON."""
        return json.loads(self.text)


class PoliteClient:
    """HTTP client that rate-limits per host, retries on 429/5xx and caches 2xx bodies."""

    def __init__(
        self,
        user_agent: str,
        *,
        min_intervals: Mapping[str, float] | None = None,
        default_min_interval: float = 1.0,
        cache_dir: Path | None = None,
        use_cache: bool = True,
        cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base_seconds: float = 1.0,
        session: Session | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._user_agent = user_agent
        self._min_intervals = dict(min_intervals or {})
        self._default_min_interval = default_min_interval
        self._cache_dir = cache_dir
        self._use_cache = use_cache
        self._cache_ttl_seconds = cache_ttl_seconds
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff_base_seconds = backoff_base_seconds
        self._session: Session = session or requests.Session()
        self._clock = clock
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._last_request_at: dict[str, float] = {}

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        """Send a GET request (cached when successful)."""
        return self._request("GET", url, params=params, headers=headers)

    def post_json(
        self,
        url: str,
        payload: Any,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        """Send a POST request with a JSON body (cached when successful)."""
        return self._request("POST", url, json_body=payload, headers=headers)

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        prepared = requests.Request(
            method,
            url,
            params=params,
            json=json_body,
            headers={"User-Agent": self._user_agent, **(headers or {})},
        ).prepare()
        key = cache_key(method, prepared.url or url, prepared.body)

        cached = self._read_cache(key)
        if cached is not None:
            logger.debug("cache hit %s %s", method, prepared.url)
            return cached

        response = self._send_with_retries(prepared)
        if response.ok:
            self._write_cache(key, response)
        return response

    def _send_with_retries(self, prepared: requests.PreparedRequest) -> HttpResponse:
        url = prepared.url or ""
        for attempt in range(self._max_retries + 1):
            self._wait_for_slot(url)
            try:
                raw = self._session.send(prepared, timeout=self._timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                if attempt == self._max_retries:
                    raise NetworkError(f"{prepared.method} {url} failed: {exc}") from exc
                delay = self._backoff_delay(attempt, None)
                logger.warning("network error on %s (%s), retrying in %.1fs", url, exc, delay)
            except requests.RequestException as exc:
                # Not transient (redirect loop, invalid URL...): retrying would not help.
                raise NetworkError(f"{prepared.method} {url} failed: {exc}") from exc
            else:
                if raw.status_code not in RETRYABLE_STATUS:
                    return HttpResponse(url=url, status_code=raw.status_code, text=raw.text)
                if attempt == self._max_retries:
                    raise NetworkError(
                        f"{prepared.method} {url} failed with HTTP {raw.status_code} "
                        f"after {self._max_retries} retries"
                    )
                delay = self._backoff_delay(attempt, raw.headers.get("Retry-After"))
                logger.warning("HTTP %s on %s, retrying in %.1fs", raw.status_code, url, delay)
            self._sleep(delay)
        raise AssertionError("unreachable")

    def _backoff_delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after is not None:
            try:
                return max(0.0, float(retry_after))
            except ValueError:
                logger.debug("ignoring non-numeric Retry-After header: %r", retry_after)
        return self._backoff_base_seconds * 2**attempt

    def _rate_limit_key(self, url: str) -> str:
        """Return the configured domain covering ``url`` (subdomains included), else its host."""
        host = urlparse(url).hostname or ""
        for domain in self._min_intervals:
            if host == domain or host.endswith(f".{domain}"):
                return domain
        return host

    def _wait_for_slot(self, url: str) -> None:
        key = self._rate_limit_key(url)
        interval = self._min_intervals.get(key, self._default_min_interval)
        last = self._last_request_at.get(key)
        if last is not None:
            remaining = interval - (self._clock() - last)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request_at[key] = self._clock()

    def _cache_path(self, key: str) -> Path | None:
        return self._cache_dir / f"{key}.json" if self._cache_dir is not None else None

    def _read_cache(self, key: str) -> HttpResponse | None:
        path = self._cache_path(key)
        if not self._use_cache or path is None or not path.is_file():
            return None
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            if self._wall_clock() - entry["stored_at"] > self._cache_ttl_seconds:
                return None
            return HttpResponse(entry["url"], entry["status_code"], entry["text"], from_cache=True)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("ignoring unreadable cache entry %s: %s", path, exc)
            return None

    def _write_cache(self, key: str, response: HttpResponse) -> None:
        path = self._cache_path(key)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "stored_at": self._wall_clock(),
            "url": response.url,
            "status_code": response.status_code,
            "text": response.text,
        }
        path.write_text(json.dumps(entry), encoding="utf-8")


def cache_key(method: str, url: str, body: bytes | str | None) -> str:
    """Return ``sha256(method + url + body)`` as a hex string."""
    if isinstance(body, str):
        body = body.encode("utf-8")
    digest = hashlib.sha256()
    digest.update(method.upper().encode("utf-8"))
    digest.update(url.encode("utf-8"))
    digest.update(body or b"")
    return digest.hexdigest()
