"""Bandcamp collector: seed release supporters → fan pages → fan collections.

Structure verified against live pages (October 2026), see ``tests/fixtures/bandcamp_*``:

* release page: supporters are ``<a href="https://bandcamp.com/<username>?from=fanthanks">``;
* fan page: ``<div id="pagedata" data-blob="...">`` holds ``fan_data.fan_id``,
  ``item_cache.collection`` (first page) and ``collection_data.{last_token,item_count}``;
* next pages: ``POST /api/fancollection/1/collection_items``. Its top-level ``last_token``
  only points ~20 items further (the native batch size) whatever ``count`` is, so the cursor
  for the next request is the ``token`` of the last returned item.

* any release page: ``og:site_name`` and the JSON-LD ``publisher`` give the account's display
  name and, when set, its ``foundingLocation`` (used by the enrichment step).

Items on a label's custom domain (e.g. ``uttu.club``) still carry the Bandcamp account in
``url_hints.subdomain``, which is therefore preferred over the ``item_url`` host.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from label_scout import storage
from label_scout.collectors._parsing import as_mapping, optional_str
from label_scout.config import BandcampConfig
from label_scout.http_client import NetworkError, PoliteClient
from label_scout.models import BandcampAccount, BandcampFan, BandcampItem
from label_scout.normalize import bandcamp_account

logger = logging.getLogger(__name__)

FAN_PAGE_URL = "https://bandcamp.com/{username}"
COLLECTION_ITEMS_URL = "https://bandcamp.com/api/fancollection/1/collection_items"
COLLECTION_PAGE_SIZE = 100
MANUAL_SOURCE = "manual"
SUPPORTER_MARKER = "from=fanthanks"

STATUS_OK = "ok"
STATUS_PRIVATE = "private"
STATUS_ERROR = "error"


@dataclass(frozen=True)
class FanPage:
    """First page of a fan's collection, as embedded in the fan page."""

    fan_id: int | None
    items: tuple[BandcampItem, ...]
    last_token: str | None
    item_count: int


@dataclass(frozen=True)
class CollectionPage:
    """One page returned by the ``collection_items`` endpoint."""

    items: tuple[BandcampItem, ...]
    more_available: bool
    last_token: str | None


@dataclass(frozen=True)
class BandcampRunStats:
    """Summary of a Bandcamp collection run."""

    fans_total: int
    fans_ok: int
    fans_private: int
    fans_error: int
    items: int


def parse_supporters(html: str) -> list[str]:
    """Return the unique supporter usernames of a release page, in page order."""
    soup = BeautifulSoup(html, "html.parser")
    usernames: dict[str, None] = {}
    for link in soup.find_all("a", href=True):
        href = str(link["href"])
        if SUPPORTER_MARKER not in href:
            continue
        parsed = urlparse(href)
        username = parsed.path.strip("/").split("/")[0]
        if parsed.hostname == "bandcamp.com" and username:
            usernames.setdefault(username, None)
    return list(usernames)


def parse_fan_page(html: str, username: str) -> FanPage | None:
    """Parse a fan page; return ``None`` when it has no readable ``pagedata`` blob."""
    soup = BeautifulSoup(html, "html.parser")
    pagedata = soup.find("div", id="pagedata")
    blob_text = pagedata.get("data-blob") if pagedata is not None else None
    if not blob_text:
        return None
    try:
        blob = json.loads(str(blob_text))
    except ValueError:
        logger.warning("fan %s: pagedata blob is not valid JSON", username)
        return None
    fan_data = as_mapping(blob.get("fan_data"))
    collection_data = as_mapping(blob.get("collection_data"))
    first_page = as_mapping(as_mapping(blob.get("item_cache")).get("collection"))
    fan_id = fan_data.get("fan_id")
    item_count = collection_data.get("item_count")
    return FanPage(
        fan_id=fan_id if isinstance(fan_id, int) else None,
        items=parse_items(first_page.values(), username),
        last_token=collection_data.get("last_token") or None,
        item_count=item_count if isinstance(item_count, int) else 0,
    )


def parse_account_profile(html: str, account: str) -> BandcampAccount:
    """Read the account's display name and location from a release or ``/music`` page."""
    soup = BeautifulSoup(html, "html.parser")
    publisher = as_mapping(_json_ld(soup).get("publisher"))
    site_name = soup.find("meta", attrs={"property": "og:site_name"})
    name = optional_str(publisher.get("name")) or optional_str(
        site_name.get("content") if site_name is not None else None
    )
    location = optional_str(as_mapping(publisher.get("foundingLocation")).get("name"))
    if location is None:
        location_tag = soup.find("span", class_="location")
        location = optional_str(location_tag.get_text() if location_tag is not None else None)
    return BandcampAccount(account=account, name=name, location=location)


def _json_ld(soup: BeautifulSoup) -> Mapping[str, Any]:
    script = soup.find("script", type="application/ld+json")
    if script is None or not script.string:
        return {}
    try:
        return as_mapping(json.loads(script.string))
    except ValueError:
        logger.debug("ignoring invalid JSON-LD block")
        return {}


def parse_collection_page(payload: Any, username: str) -> CollectionPage:
    """Parse a ``collection_items`` JSON response (cursor = last item's ``token``)."""
    data = as_mapping(payload)
    raw_items = data.get("items")
    raw_items = raw_items if isinstance(raw_items, list) else []
    last_item_token = as_mapping(raw_items[-1]).get("token") if raw_items else None
    return CollectionPage(
        items=parse_items(raw_items, username),
        more_available=bool(data.get("more_available")) and bool(raw_items),
        last_token=last_item_token or data.get("last_token") or None,
    )


def parse_items(raw_items: Iterable[Any], username: str) -> tuple[BandcampItem, ...]:
    """Convert raw collection entries to items, skipping (and logging) unusable ones."""
    items = []
    for raw in raw_items:
        item = parse_item(raw, username)
        if item is None:
            logger.debug("fan %s: skipping item without url/account: %r", username, raw)
        else:
            items.append(item)
    return tuple(items)


def parse_item(raw: Any, username: str) -> BandcampItem | None:
    """Convert one raw collection entry; ``None`` if it has no URL or account."""
    data = as_mapping(raw)
    item_url = data.get("item_url")
    if not isinstance(item_url, str) or not item_url:
        return None
    account = item_account(data)
    if account is None:
        return None
    return BandcampItem(
        username=username,
        item_url=item_url,
        account=account,
        band_name=optional_str(data.get("band_name")),
        item_title=optional_str(data.get("item_title")),
        item_type=optional_str(data.get("item_type")),
    )


def item_account(data: Mapping[str, Any]) -> str | None:
    """Return the Bandcamp account of an item (``url_hints.subdomain``, else URL host)."""
    subdomain = as_mapping(data.get("url_hints")).get("subdomain")
    if isinstance(subdomain, str) and subdomain.strip():
        return subdomain.strip().lower()
    item_url = data.get("item_url")
    return bandcamp_account(item_url) if isinstance(item_url, str) else None


def collect(
    client: PoliteClient,
    connection: sqlite3.Connection,
    settings: BandcampConfig,
    *,
    limit_fans: int | None = None,
) -> BandcampRunStats:
    """Discover fans from the seed releases, fetch their collections and store everything.

    Raises :class:`NetworkError` only when no fan could be reached at all.
    """
    fans = discover_fans(client, settings)
    if limit_fans is not None:
        fans = dict(list(fans.items())[:limit_fans])
    if not fans:
        raise NetworkError("no Bandcamp fans found (seed pages unreachable or empty)")

    counts = {STATUS_OK: 0, STATUS_PRIVATE: 0, STATUS_ERROR: 0}
    total_items = 0
    for index, (username, source_url) in enumerate(fans.items(), start=1):
        fan, items = fetch_fan(client, username, source_url, settings.max_items_per_fan)
        storage.upsert_fan(connection, fan)
        if fan.status == STATUS_OK:
            total_items += storage.replace_fan_items(connection, username, items)
        counts[fan.status] += 1
        logger.info(
            "fan %d/%d: %s (%d items, %s)", index, len(fans), username, len(items), fan.status
        )

    if counts[STATUS_ERROR] == len(fans):
        raise NetworkError("every Bandcamp fan page failed to download")
    return BandcampRunStats(
        fans_total=len(fans),
        fans_ok=counts[STATUS_OK],
        fans_private=counts[STATUS_PRIVATE],
        fans_error=counts[STATUS_ERROR],
        items=total_items,
    )


def discover_fans(client: PoliteClient, settings: BandcampConfig) -> dict[str, str]:
    """Return ``{username: source_url}`` from seed release supporters plus manual fans."""
    fans: dict[str, str] = {}
    for seed in settings.seed_releases:
        try:
            response = client.get(seed)
        except NetworkError as exc:
            logger.error("seed %s: %s", seed, exc)
            continue
        if not response.ok:
            logger.error("seed %s: HTTP %s", seed, response.status_code)
            continue
        supporters = parse_supporters(response.text)
        logger.info("seed %s: %d supporters", seed, len(supporters))
        for username in supporters:
            fans.setdefault(username, seed)
    for username in settings.extra_fans:
        fans.setdefault(username, MANUAL_SOURCE)
    return fans


def fetch_fan(
    client: PoliteClient, username: str, source_url: str, max_items: int
) -> tuple[BandcampFan, tuple[BandcampItem, ...]]:
    """Download one fan's collection (up to ``max_items``); never raises on fan-level errors."""
    try:
        response = client.get(FAN_PAGE_URL.format(username=username))
    except NetworkError as exc:
        logger.warning("fan %s: %s", username, exc)
        return BandcampFan(username, None, source_url, STATUS_ERROR), ()
    page = parse_fan_page(response.text, username) if response.ok else None
    if page is None:
        logger.warning("fan %s: unreadable fan page (HTTP %s)", username, response.status_code)
        return BandcampFan(username, None, source_url, STATUS_ERROR), ()
    if not page.items:
        logger.info("fan %s: private or empty collection, skipped", username)
        return BandcampFan(username, page.fan_id, source_url, STATUS_PRIVATE), ()

    items = _unique_by_url([*page.items, *_fetch_more_items(client, page, username, max_items)])
    return BandcampFan(username, page.fan_id, source_url, STATUS_OK), items[:max_items]


def _fetch_more_items(
    client: PoliteClient, page: FanPage, username: str, max_items: int
) -> list[BandcampItem]:
    """Follow the pagination token until ``max_items`` or the end of the collection."""
    items: list[BandcampItem] = []
    token = page.last_token
    more = page.item_count > len(page.items)
    while more and token and page.fan_id is not None and len(page.items) + len(items) < max_items:
        payload = {"fan_id": page.fan_id, "older_than_token": token, "count": COLLECTION_PAGE_SIZE}
        try:
            response = client.post_json(COLLECTION_ITEMS_URL, payload)
            next_page = parse_collection_page(response.json(), username) if response.ok else None
        except (NetworkError, ValueError) as exc:
            logger.warning("fan %s: pagination stopped: %s", username, exc)
            break
        if next_page is None:
            logger.warning("fan %s: pagination stopped: HTTP %s", username, response.status_code)
            break
        items.extend(next_page.items)
        more, token = next_page.more_available, next_page.last_token
    return items


def _unique_by_url(items: Iterable[BandcampItem]) -> tuple[BandcampItem, ...]:
    """Drop repeated item URLs, keeping the first occurrence."""
    unique: dict[str, BandcampItem] = {}
    for item in items:
        unique.setdefault(item.item_url, item)
    return tuple(unique.values())
