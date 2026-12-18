"""Name and URL normalisation used to match labels across platforms."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlparse

GENERIC_SUFFIXES: tuple[str, ...] = ("recordings", "records", "digital", "label", "music", "rec")

_DISCOGS_DUPLICATE_SUFFIX = re.compile(r"\s*\(\d+\)\s*$")
_MIN_KEY_LENGTH = 3
_BANDCAMP_DOMAIN = ".bandcamp.com"
_RESERVED_SUBDOMAINS = frozenset({"www"})
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
NON_COUNTRIES = frozenset({"worldwide", "unknown"})  # Discogs areas that say nothing of origin


def label_key(name: str) -> str:
    """Return the normalised key used to merge a label across platforms.

    >>> label_key("Organic Society (2)")
    'organicsociety'
    >>> label_key("organicsociety")
    'organicsociety'
    >>> label_key("Cocoon Recordings")
    'cocoon'
    >>> label_key("Mëlodie Records")
    'melodie'

    Accents are removed but non-Latin letters are kept, so labels written in Cyrillic or
    Arabic script do not all collapse to an empty key:

    >>> label_key("Петров")
    'петров'
    """
    return _strip_generic_suffixes(compact_name(clean_label_name(name)))


def compact_name(name: str) -> str:
    """Casefolded letters and digits only, accents removed (no suffix stripping).

    Two names with the same compact form differ only by case, accents or punctuation:

    >>> compact_name("20/20 Vision") == compact_name("20:20 Vision")
    True
    >>> compact_name("Defected Records") == compact_name("Defected")
    False
    """
    decomposed = unicodedata.normalize("NFKD", name).casefold()
    return "".join(
        char for char in decomposed if char.isalnum() and not unicodedata.combining(char)
    )


def is_numbered_variant(name: str) -> bool:
    """True for Discogs' disambiguated duplicates such as ``"Resonance (5)"``."""
    return _DISCOGS_DUPLICATE_SUFFIX.search(name) is not None


def country_from_location(location: str | None) -> str | None:
    """Country part of a Bandcamp location (``"Bucharest, Romania"`` -> ``"Romania"``).

    >>> country_from_location("Bucharest, Romania"), country_from_location("Tunisia")
    ('Romania', 'Tunisia')
    """
    if not location:
        return None
    return location.rsplit(",", 1)[-1].strip() or None


def is_non_country(country: str) -> bool:
    """True for Discogs release areas that are not a place of origin (e.g. ``Worldwide``)."""
    return country.strip().casefold() in NON_COUNTRIES


def same_country(bandcamp_country: str, discogs_country: str) -> bool:
    """Compare countries, ignoring Discogs' long forms (``"Moldova, Republic of"``).

    >>> same_country("Moldova", "Moldova, Republic of"), same_country("UK", "US")
    (True, False)
    """
    official = discogs_country.split(",", 1)[0]
    return bandcamp_country.strip().casefold() == official.strip().casefold()


def clean_label_name(name: str) -> str:
    """Remove the Discogs duplicate-name suffix, e.g. ``"Organic Society (2)"``.

    >>> clean_label_name("Organic Society (2)")
    'Organic Society'
    """
    return _DISCOGS_DUPLICATE_SUFFIX.sub("", name).strip()


def _strip_generic_suffixes(key: str) -> str:
    """Repeatedly remove generic suffixes while at least 3 characters remain."""
    stripped = True
    while stripped:
        stripped = False
        for suffix in GENERIC_SUFFIXES:
            if key.endswith(suffix) and len(key) - len(suffix) >= _MIN_KEY_LENGTH:
                key = key[: -len(suffix)]
                stripped = True
                break
    return key


def bandcamp_account(url: str) -> str | None:
    """Return the Bandcamp account (subdomain) of a ``*.bandcamp.com`` URL, else ``None``.

    >>> bandcamp_account("https://organicsociety.bandcamp.com/album/enter-the-gisco-nsm006")
    'organicsociety'
    >>> bandcamp_account("https://bandcamp.com/somefan") is None
    True
    """
    host = urlparse(url.strip()).hostname
    if not host or not host.endswith(_BANDCAMP_DOMAIN):
        return None
    account = host[: -len(_BANDCAMP_DOMAIN)]
    if not account or "." in account or account in _RESERVED_SUBDOMAINS:
        return None
    return account


def extract_emails(text: str | None) -> tuple[str, ...]:
    """Email addresses found in free text, in order, without duplicates.

    >>> extract_emails("Demos: demo@label.ro (no attachments). Info: Info@Label.ro, demo@label.ro")
    ('demo@label.ro', 'Info@Label.ro')
    """
    if not text:
        return ()
    found: dict[str, str] = {}
    for email in _EMAIL.findall(text):
        found.setdefault(email.casefold(), email.rstrip("."))
    return tuple(found.values())
