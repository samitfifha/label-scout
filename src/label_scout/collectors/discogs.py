"""Discogs collector: one database search per (style, year), stored as releases.

Structure verified against the live API (October 2026), see ``tests/fixtures/discogs_search.json``:
``year`` is a string, ``label`` is a list (often with repeats), ``country`` may be ``"Unknown"``.
Searching also works without a token, at 25 requests/min instead of 60.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from label_scout import storage
from label_scout.collectors._parsing import as_mapping, optional_str, to_int
from label_scout.config import DiscogsConfig
from label_scout.http_client import NetworkError, PoliteClient
from label_scout.models import DiscogsLabel, DiscogsRelease
from label_scout.normalize import label_key

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.discogs.com/database/search"
LABEL_URL = "https://api.discogs.com/labels/{label_id}"
RESULTS_PER_PAGE = 100
UNAUTHENTICATED_MIN_INTERVAL = 2.5  # 25 requests/min without a token
UNKNOWN_COUNTRIES = frozenset({"", "unknown"})
TITLE_SEPARATOR = " - "
LABEL_SEARCH_SIZE = 10


@dataclass(frozen=True)
class SearchPage:
    """One page of search results."""

    releases: tuple[DiscogsRelease, ...]
    page: int
    pages: int


@dataclass(frozen=True)
class DiscogsRunStats:
    """Summary of a Discogs collection run."""

    queries: int
    failed_queries: int
    releases: int  # unique releases stored


def parse_search_page(payload: Any, ignored_labels: Collection[str] = ()) -> SearchPage:
    """Parse a search response, dropping results without a usable (non-ignored) label."""
    data = as_mapping(payload)
    pagination = as_mapping(data.get("pagination"))
    raw_results = data.get("results")
    releases = []
    for raw in raw_results if isinstance(raw_results, list) else ():
        release = parse_result(raw, ignored_labels)
        if release is None:
            logger.debug("skipping Discogs result: %r", as_mapping(raw).get("id"))
        else:
            releases.append(release)
    return SearchPage(
        releases=tuple(releases),
        page=to_int(pagination.get("page")) or 1,
        pages=to_int(pagination.get("pages")) or 0,
    )


def parse_result(raw: Any, ignored_labels: Collection[str] = ()) -> DiscogsRelease | None:
    """Convert one search result; ``None`` without an id or a usable primary label."""
    data = as_mapping(raw)
    release_id = to_int(data.get("id"))
    label = _primary_label(data.get("label"))
    if release_id is None or label is None or is_ignored_label(label, ignored_labels):
        return None
    artist, title = split_title(data.get("title"))
    styles = data.get("style")
    return DiscogsRelease(
        release_id=release_id,
        label=label,
        artist=artist,
        title=title,
        year=to_int(data.get("year")),
        country=_country(data.get("country")),
        styles=tuple(s for s in styles if isinstance(s, str)) if isinstance(styles, list) else (),
        catno=optional_str(data.get("catno")),
    )


def _primary_label(labels: Any) -> str | None:
    """The first label of the result's label list (Discogs repeats labels in that list)."""
    if not isinstance(labels, list) or not labels:
        return None
    return optional_str(labels[0])


def _country(value: Any) -> str | None:
    country = optional_str(value)
    return None if country is None or country.casefold() in UNKNOWN_COUNTRIES else country


def split_title(value: Any) -> tuple[str | None, str | None]:
    """Split a Discogs ``"Artist - Title"`` string.

    >>> split_title("Eli & Fur - Air")
    ('Eli & Fur', 'Air')
    >>> split_title("Untitled")
    (None, 'Untitled')
    """
    if not isinstance(value, str) or not value.strip():
        return None, None
    artist, separator, title = value.partition(TITLE_SEPARATOR)
    if not separator:
        return None, value.strip()
    return artist.strip() or None, title.strip() or None


def is_ignored_label(label: str, ignored_labels: Collection[str]) -> bool:
    """True for ignored names, including Discogs variants like ``Not On Label (X Self-released)``.

    >>> is_ignored_label("Not On Label (Gisco Self-released)", ["Not On Label"])
    True
    >>> is_ignored_label("Notable Records", ["Not On Label"])
    False
    """
    name = label.casefold()
    for ignored in ignored_labels:
        wanted = ignored.casefold()
        if name == wanted or name.startswith(f"{wanted} ("):
            return True
    return False


def collect(
    client: PoliteClient,
    connection: sqlite3.Connection,
    settings: DiscogsConfig,
    token: str | None,
) -> DiscogsRunStats:
    """Run every (style, year) search and store unique releases.

    Raises :class:`NetworkError` only when every query failed.
    """
    headers = auth_headers(token)
    queries = [(style, year) for style in settings.styles for year in settings.years]
    seen: set[int] = set()
    failed = 0
    for index, (style, year) in enumerate(queries, start=1):
        try:
            releases = _run_query(client, settings, style, year, headers)
        except NetworkError as exc:
            logger.warning("query %s %s failed: %s", style, year, exc)
            failed += 1
            continue
        new = [release for release in releases if release.release_id not in seen]
        seen.update(release.release_id for release in new)
        storage.upsert_releases(connection, new)
        logger.info(
            "query %d/%d: %s %s (%d releases, %d new)",
            index,
            len(queries),
            style,
            year,
            len(releases),
            len(new),
        )
    if queries and failed == len(queries):
        raise NetworkError("every Discogs query failed")
    return DiscogsRunStats(queries=len(queries), failed_queries=failed, releases=len(seen))


def auth_headers(token: str | None) -> dict[str, str]:
    """Discogs authorization header, or none for anonymous access."""
    return {"Authorization": f"Discogs token={token}"} if token else {}


def _run_query(
    client: PoliteClient,
    settings: DiscogsConfig,
    style: str,
    year: int,
    headers: Mapping[str, str],
) -> list[DiscogsRelease]:
    """Fetch the scene releases of one (style, year)."""
    return search_releases(
        client,
        {"genre": settings.genre, "style": style, "year": year},
        headers,
        max_pages=settings.max_pages_per_query,
        ignored_labels=settings.ignored_labels,
    )


def search_releases(
    client: PoliteClient,
    filters: Mapping[str, Any],
    headers: Mapping[str, str],
    *,
    max_pages: int,
    ignored_labels: Collection[str] = (),
) -> list[DiscogsRelease]:
    """Fetch up to ``max_pages`` pages of a release search with the given filters."""
    releases: list[DiscogsRelease] = []
    for page_number in range(1, max_pages + 1):
        params = {**filters, "type": "release", "per_page": RESULTS_PER_PAGE, "page": page_number}
        page = parse_search_page(_search(client, params, headers), ignored_labels)
        releases.extend(page.releases)
        if page_number >= page.pages:
            break
    return releases


@dataclass(frozen=True)
class LabelHit:
    """A label found by a ``type=label`` search."""

    name: str
    label_id: int | None


def find_label_candidates(
    client: PoliteClient, name: str, wanted_keys: Collection[str], headers: Mapping[str, str]
) -> list[LabelHit]:
    """Search Discogs labels by ``name``; return the hits whose key is wanted, in order."""
    params = {"type": "label", "q": name, "per_page": LABEL_SEARCH_SIZE}
    hits = parse_label_search(_search(client, params, headers))
    return [hit for hit in hits if label_key(hit.name) in wanted_keys]


def fetch_label(client: PoliteClient, label_id: int, headers: Mapping[str, str]) -> DiscogsLabel:
    """The Discogs label page ``label_id`` (name, contact, links)."""
    response = client.get(LABEL_URL.format(label_id=label_id), headers=headers)
    if not response.ok:
        raise NetworkError(f"Discogs label {label_id}: HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise NetworkError(f"invalid JSON from Discogs: {exc}") from exc
    label = parse_label(payload, label_id)
    if label is None:
        raise NetworkError(f"Discogs label {label_id} has no name")
    return label


def parse_label(payload: Any, label_id: int) -> DiscogsLabel | None:
    """Parse a ``/labels/{id}`` response; ``None`` without a name."""
    data = as_mapping(payload)
    name = optional_str(data.get("name"))
    if name is None:
        return None
    urls = data.get("urls")
    return DiscogsLabel(
        label_id=to_int(data.get("id")) or label_id,
        name=name,
        contact_info=optional_str(data.get("contact_info")),
        urls=tuple(u.strip() for u in urls if isinstance(u, str) and u.strip())
        if isinstance(urls, list)
        else (),
    )


def parse_label_search(payload: Any) -> list[LabelHit]:
    """Return the labels of a ``type=label`` search response, in result order."""
    results = as_mapping(payload).get("results")
    hits = []
    for raw in results if isinstance(results, list) else ():
        data = as_mapping(raw)
        title = optional_str(data.get("title"))
        if title and data.get("type", "label") == "label":
            hits.append(LabelHit(title, to_int(data.get("id"))))
    return hits


def _search(client: PoliteClient, params: Mapping[str, Any], headers: Mapping[str, str]) -> Any:
    """GET the search endpoint and decode JSON; raise :class:`NetworkError` on failure."""
    response = client.get(SEARCH_URL, params=params, headers=headers)
    if not response.ok:
        raise NetworkError(f"HTTP {response.status_code}: {response.text[:200]}")
    try:
        return response.json()
    except ValueError as exc:
        raise NetworkError(f"invalid JSON from Discogs: {exc}") from exc
