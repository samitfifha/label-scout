"""Links added from the dashboard (``inputs.yaml``): extra seed releases and tracked labels.

The file is written by the dashboard and read by every run, on top of ``config.yaml``. Pure
functions: parsing, validation and immutable updates. Persistence lives in ``stores.py``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from urllib.parse import ParseResult, urlparse, urlunparse

import yaml

from label_scout.normalize import bandcamp_account

SEED_RELEASES = "seed_releases"
TRACKED_LABELS = "tracked_labels"
KINDS = (SEED_RELEASES, TRACKED_LABELS)

KIND_BANDCAMP = "bandcamp"
KIND_DISCOGS = "discogs"

_RELEASE_PATH = re.compile(r"^/(album|track)/[^/]+/?$")
_DISCOGS_LABEL_PATH = re.compile(r"/label/(\d+)")
_DISCOGS_HOSTS = frozenset({"discogs.com", "www.discogs.com"})
_HEADER = "# Managed by the Label Scout dashboard: links added on top of config.yaml.\n"


class InputsError(ValueError):
    """Raised for an invalid link or an unreadable inputs file."""


@dataclass(frozen=True)
class InputLink:
    """One link added by a user."""

    url: str
    note: str = ""
    added_at: str = ""  # ISO date


@dataclass(frozen=True)
class Inputs:
    """Every link added from the dashboard."""

    seed_releases: tuple[InputLink, ...] = ()
    tracked_labels: tuple[InputLink, ...] = ()

    def links(self, kind: str) -> tuple[InputLink, ...]:
        """Links of one kind (``seed_releases`` or ``tracked_labels``)."""
        _check_kind(kind)
        return getattr(self, kind)


@dataclass(frozen=True)
class LabelTarget:
    """What a tracked-label URL points to."""

    kind: str  # bandcamp | discogs
    url: str
    account: str | None = None  # Bandcamp account
    discogs_id: int | None = None  # Discogs label id


def parse_inputs(text: str | None) -> Inputs:
    """Parse ``inputs.yaml`` content (``None`` or empty means no links)."""
    if not text or not text.strip():
        return Inputs()
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise InputsError(f"inputs file is not valid YAML: {exc}") from exc
    if raw is None:
        return Inputs()
    if not isinstance(raw, dict):
        raise InputsError("inputs file must be a mapping")
    return Inputs(**{kind: _parse_links(raw.get(kind), kind) for kind in KINDS})


def dump_inputs(inputs: Inputs) -> str:
    """Serialise links to ``inputs.yaml`` content (stable order, readable diffs)."""
    data = {
        kind: [
            {"url": link.url, "note": link.note, "added_at": link.added_at}
            for link in inputs.links(kind)
        ]
        for kind in KINDS
    }
    return _HEADER + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def add_link(inputs: Inputs, kind: str, link: InputLink) -> Inputs:
    """Return ``inputs`` with ``link`` appended; raise if the URL is invalid or already there."""
    url = validate_link(kind, link.url)
    existing = inputs.links(kind)
    if any(item.url == url for item in existing):
        raise InputsError("this link is already in the list")
    return replace(inputs, **{kind: (*existing, replace(link, url=url))})


def remove_link(inputs: Inputs, kind: str, url: str) -> Inputs:
    """Return ``inputs`` without the link ``url`` (no-op if absent)."""
    return replace(inputs, **{kind: tuple(i for i in inputs.links(kind) if i.url != url)})


def validate_link(kind: str, url: str) -> str:
    """Validate a link for ``kind`` and return its canonical form."""
    _check_kind(kind)
    if kind == SEED_RELEASES:
        return normalize_release_url(url)
    return label_target(url).url


def normalize_release_url(url: str) -> str:
    """Canonical Bandcamp release URL (``https``, no query or fragment).

    Custom domains are accepted: they are Bandcamp release pages too.

    >>> normalize_release_url("http://a.bandcamp.com/album/x?from=search#t1")
    'https://a.bandcamp.com/album/x'
    """
    parsed = _parse_http_url(url)
    if not _RELEASE_PATH.match(parsed.path):
        raise InputsError("a seed must be a Bandcamp release link (.../album/... or .../track/...)")
    return urlunparse(("https", parsed.netloc.lower(), parsed.path.rstrip("/"), "", "", ""))


def label_target(url: str) -> LabelTarget:
    """Classify a tracked-label URL (any page of a Bandcamp account, or a Discogs label).

    >>> label_target("https://welterrecords.bandcamp.com/music").account
    'welterrecords'
    >>> label_target("https://www.discogs.com/fr/label/1232548-Welter-Records").discogs_id
    1232548
    """
    parsed = _parse_http_url(url)
    host = parsed.netloc.lower()
    account = bandcamp_account(f"https://{host}/")
    if account is not None:
        path = parsed.path.rstrip("/")
        page = path if _RELEASE_PATH.match(path) else "/music"
        return LabelTarget(KIND_BANDCAMP, f"https://{host}{page}", account=account)
    match = _DISCOGS_LABEL_PATH.search(parsed.path)
    if host in _DISCOGS_HOSTS and match:
        label_id = int(match.group(1))
        return LabelTarget(
            KIND_DISCOGS, f"https://www.discogs.com/label/{label_id}", discogs_id=label_id
        )
    raise InputsError("a label must be a Bandcamp page (xxx.bandcamp.com) or a Discogs label link")


def _parse_links(value: object, kind: str) -> tuple[InputLink, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise InputsError(f"'{kind}' must be a list")
    links = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            raise InputsError(f"every '{kind}' entry needs a 'url'")
        links.append(
            InputLink(
                url=item["url"].strip(),
                note=str(item.get("note") or "").strip(),
                added_at=str(item.get("added_at") or "").strip(),
            )
        )
    return tuple(links)


def _parse_http_url(url: str) -> ParseResult:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise InputsError("enter a full link starting with https://")
    return parsed


def _check_kind(kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown link kind: {kind}")
