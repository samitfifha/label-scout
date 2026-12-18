"""Tracked labels: labels added from the dashboard, ranked even without fan overlap.

* a Bandcamp link: read the account's name and location (from the given release page, or
  the account's ``/music`` page), then match and fetch its Discogs label like enrichment;
* a Discogs link: read the label's name, then fetch its releases.

Results go to the usual tables plus ``tracked_labels``, which the aggregation uses to keep
these labels in the ranking.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

from label_scout import storage
from label_scout.collectors import discogs, enrich
from label_scout.config import Config
from label_scout.http_client import NetworkError, PoliteClient
from label_scout.inputs import KIND_BANDCAMP, InputsError, LabelTarget, label_target
from label_scout.models import DiscogsRelease, TrackedLabel

logger = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_ERROR = "error"


@dataclass(frozen=True)
class TrackedRunStats:
    """Summary of a tracked-labels run."""

    labels: int
    resolved: int
    discogs_matches: int
    releases: int


def collect(
    client: PoliteClient, connection: sqlite3.Connection, config: Config, token: str | None
) -> TrackedRunStats:
    """Resolve every tracked label and store what was found. Never raises for one label."""
    headers = discogs.auth_headers(token)
    resolved: list[TrackedLabel] = []
    releases_total = 0
    for index, url in enumerate(config.tracked_labels, start=1):
        try:
            target = label_target(url)
            label, releases = resolve(client, connection, target, config, headers)
        except (InputsError, NetworkError) as exc:
            logger.warning("tracked label %s: %s", url, exc)
            resolved.append(TrackedLabel(url=url, kind="", status=STATUS_ERROR))
            continue
        storage.upsert_releases(connection, releases)
        releases_total += len(releases)
        resolved.append(label)
        logger.info(
            "tracked %d/%d: %s -> %s (%d releases)",
            index,
            len(config.tracked_labels),
            url,
            label.discogs_name or label.account,
            len(releases),
        )
    storage.replace_tracked_labels(connection, resolved)
    return TrackedRunStats(
        labels=len(resolved),
        resolved=sum(label.status == STATUS_OK for label in resolved),
        discogs_matches=sum(label.discogs_name is not None for label in resolved),
        releases=releases_total,
    )


def resolve(
    client: PoliteClient,
    connection: sqlite3.Connection,
    target: LabelTarget,
    config: Config,
    headers: dict[str, str],
) -> tuple[TrackedLabel, list[DiscogsRelease]]:
    """Resolve one tracked label into its stored identity and Discogs releases."""
    if target.kind == KIND_BANDCAMP and target.account is not None:
        profile = enrich.fetch_profile(client, target.account, target.url)
        match = enrich.match_discogs(client, profile, config, headers)
        enrich.store_match(connection, match)
        label = TrackedLabel(
            url=target.url,
            kind=target.kind,
            account=target.account,
            discogs_name=match.profile.discogs_label,
        )
        return label, match.releases
    if target.discogs_id is None:
        raise InputsError(f"unsupported label link: {target.url}")
    page = discogs.fetch_label(client, target.discogs_id, headers)
    storage.upsert_discogs_label(connection, page)
    releases = enrich.label_releases(client, page.name, config, headers)
    return TrackedLabel(url=target.url, kind=target.kind, discogs_name=page.name), releases
