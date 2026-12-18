"""Enrichment: profile and Discogs catalogue of the Bandcamp accounts Gisco's fans share.

The generic Discogs scene searches only reach the first pages of each style and year, which
are dominated by big labels, so the small labels the fans actually buy rarely appear there.
For every account owned by at least ``enrichment.min_fans`` fans this step:

1. reads the account's display name and location from one of its release pages;
2. looks the name up in Discogs labels and keeps a result whose key matches the account;
3. stores that label's releases (all years: scoring filters the scene window itself). A label
   with no release under its own name (often an artist's namesake) does not count as a match,
   and a loose name match must be confirmed by country (see :func:`match_discogs`).

Bandcamp account slugs (``welterrecords``) are not searchable on Discogs, hence step 1.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from urllib.parse import urlparse

from label_scout import storage
from label_scout.collectors import bandcamp, discogs
from label_scout.config import Config
from label_scout.http_client import NetworkError, PoliteClient
from label_scout.models import BandcampAccount, DiscogsLabel, DiscogsRelease
from label_scout.normalize import (
    bandcamp_account,
    compact_name,
    country_from_location,
    is_non_country,
    is_numbered_variant,
    label_key,
    same_country,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DiscogsMatch:
    """Result of matching a Bandcamp profile to Discogs."""

    profile: BandcampAccount  # with ``discogs_label`` set when matched
    releases: list[DiscogsRelease] = field(default_factory=list)
    label: DiscogsLabel | None = None


MAX_CANDIDATES = 3  # Discogs catalogues fetched per account at most
# Share of a loose match's releases that must come from the account's country.
MIN_COUNTRY_SHARE = 0.25


@dataclass(frozen=True)
class EnrichRunStats:
    """Summary of an enrichment run."""

    accounts: int
    profiles: int  # accounts whose release page was read
    discogs_matches: int
    releases: int  # Discogs releases stored for matched labels
    failures: int


def collect(
    client: PoliteClient, connection: sqlite3.Connection, config: Config, token: str | None
) -> EnrichRunStats:
    """Enrich every candidate account and store profiles and matched Discogs releases.

    Raises :class:`NetworkError` only when every candidate failed.
    """
    candidates = storage.enrichment_candidates(connection, config.enrichment.min_fans)
    headers = discogs.auth_headers(token)
    profiles = matches = releases = failures = 0
    for index, (account, sample_url) in enumerate(candidates, start=1):
        try:
            profile = fetch_profile(client, account, sample_url)
            match = match_discogs(client, profile, config, headers)
        except NetworkError as exc:
            logger.warning("account %s: %s", account, exc)
            failures += 1
            continue
        store_match(connection, match)
        matched, label_releases = match.profile, match.releases
        profiles += profile.name is not None
        matches += matched.discogs_label is not None
        releases += len(label_releases)
        logger.info(
            "account %d/%d: %s -> %s (%s), Discogs: %s (%d releases)",
            index,
            len(candidates),
            account,
            profile.name or "?",
            profile.location or "no location",
            matched.discogs_label or "no match",
            len(label_releases),
        )
    if candidates and failures == len(candidates):
        raise NetworkError("every enrichment candidate failed")
    return EnrichRunStats(len(candidates), profiles, matches, releases, failures)


def fetch_profile(client: PoliteClient, account: str, sample_url: str) -> BandcampAccount:
    """Read the account profile from one of its release pages (empty profile on HTTP error)."""
    response = client.get(bandcamp_release_url(account, sample_url))
    if not response.ok:
        logger.info("account %s: release page answered HTTP %s", account, response.status_code)
        return BandcampAccount(account=account)
    return bandcamp.parse_account_profile(response.text, account)


def bandcamp_release_url(account: str, item_url: str) -> str:
    """Move a custom-domain release URL onto the account's ``bandcamp.com`` subdomain.

    >>> bandcamp_release_url("unknowntotheunknown", "https://uttu.club/album/the-spirit")
    'https://unknowntotheunknown.bandcamp.com/album/the-spirit'
    """
    if bandcamp_account(item_url) == account:
        return item_url
    return f"https://{account}.bandcamp.com{urlparse(item_url).path}"


def match_discogs(
    client: PoliteClient,
    profile: BandcampAccount,
    config: Config,
    headers: dict[str, str],
) -> DiscogsMatch:
    """Find the account's Discogs label, its releases (primary label only) and its page.

    Candidates come from a Discogs label search, keeping titles with the same label key.
    A candidate is accepted when its name is the Bandcamp name (up to case, accents and
    punctuation) and it is not a ``"Name (n)"`` duplicate; otherwise (generic names such as
    ``Resonance Music`` vs ``Resonance (5)``) the Bandcamp country must account for at least
    :data:`MIN_COUNTRY_SHARE` of its releases. At most :data:`MAX_CANDIDATES` catalogues are
    fetched. The label page (contact, links) is read for the accepted candidate; failing to
    read it does not undo the match.
    """
    if profile.name is None:
        return DiscogsMatch(profile)
    wanted = {label_key(profile.name), label_key(profile.account)} - {""}
    candidates = discogs.find_label_candidates(client, profile.name, wanted, headers)
    candidates.sort(key=lambda hit: not is_exact_match(profile.name or "", hit.name))
    for hit in candidates[:MAX_CANDIDATES]:
        releases = label_releases(client, hit.name, config, headers)
        if not releases:
            logger.debug("account %s: %r has no own releases", profile.account, hit.name)
        elif is_exact_match(profile.name, hit.name) or country_confirmed(
            profile.location, releases
        ):
            matched = replace(profile, discogs_label=hit.name)
            return DiscogsMatch(matched, releases, label_page(client, hit, headers))
        else:
            logger.info(
                "account %s: rejected Discogs %r (country differs)", profile.account, hit.name
            )
    return DiscogsMatch(profile)


def label_page(
    client: PoliteClient, hit: discogs.LabelHit, headers: dict[str, str]
) -> DiscogsLabel | None:
    """The label's Discogs page, or ``None`` if unknown or unreadable (logged)."""
    if hit.label_id is None:
        return None
    try:
        return discogs.fetch_label(client, hit.label_id, headers)
    except NetworkError as exc:
        logger.warning("Discogs label page %s: %s", hit.name, exc)
        return None


def store_match(connection: sqlite3.Connection, match: DiscogsMatch) -> None:
    """Save the profile, the label's releases and its Discogs page."""
    storage.upsert_account(connection, match.profile)
    storage.upsert_releases(connection, match.releases)
    if match.label is not None:
        storage.upsert_discogs_label(connection, match.label)


def is_exact_match(bandcamp_name: str, discogs_title: str) -> bool:
    """Same name up to case, accents and punctuation, and not a Discogs ``(n)`` duplicate.

    >>> is_exact_match("dbh-music", "DBH Music"), is_exact_match("Resonance", "Resonance (5)")
    (True, False)
    """
    return not is_numbered_variant(discogs_title) and compact_name(bandcamp_name) == compact_name(
        discogs_title
    )


def country_confirmed(location: str | None, releases: Sequence[DiscogsRelease]) -> bool:
    """True when the Bandcamp country is at least :data:`MIN_COUNTRY_SHARE` of the releases.

    Only releases with a real country count ("Worldwide" and missing ones are ignored).
    """
    country = country_from_location(location)
    known = [r.country for r in releases if r.country and not is_non_country(r.country)]
    if country is None or not known:
        return False
    matching = sum(same_country(country, release_country) for release_country in known)
    return matching / len(known) >= MIN_COUNTRY_SHARE


def label_releases(
    client: PoliteClient, title: str, config: Config, headers: dict[str, str]
) -> list[DiscogsRelease]:
    """Releases whose primary label is ``title`` (the search also returns co-releases)."""
    found = discogs.search_releases(
        client,
        {"label": title},
        headers,
        max_pages=config.discogs.max_pages_per_query,
        ignored_labels=config.discogs.ignored_labels,
    )
    key = label_key(title)
    return [release for release in found if label_key(release.label) == key]
