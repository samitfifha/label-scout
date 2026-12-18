"""Load and validate ``config.yaml`` into frozen dataclasses."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml

from label_scout.inputs import Inputs, InputsError, parse_inputs

WEIGHT_KEYS: tuple[str, ...] = ("fan_overlap", "scene_activity", "openness", "recency", "region")
BOOKING_WEIGHT_KEYS: tuple[str, ...] = ("affinity", "activity", "recency", "region")
DEFAULT_BOOKING_WEIGHTS: Mapping[str, float] = MappingProxyType(
    {"affinity": 0.45, "activity": 0.25, "recency": 0.15, "region": 0.15}
)
UNKNOWN_REGION = "unknown"
OTHER_REGION = "other"

_MISSING: Any = object()


class ConfigError(ValueError):
    """Raised when the configuration file is missing or invalid."""


@dataclass(frozen=True)
class ArtistConfig:
    name: str
    aliases: tuple[str, ...]
    released_on: tuple[str, ...]
    city: str = ""  # used in pitch emails
    latest_release: str = ""  # link used in pitch emails
    links: Mapping[str, str] = field(default_factory=dict)  # name -> URL, for pitch emails


@dataclass(frozen=True)
class BandcampConfig:
    seed_releases: tuple[str, ...]
    extra_fans: tuple[str, ...]
    max_items_per_fan: int
    min_seconds_between_requests: float
    seed_keywords: tuple[str, ...] = ()  # tags accepted for new seeds, besides discogs.styles


@dataclass(frozen=True)
class DiscogsConfig:
    genre: str
    styles: tuple[str, ...]
    years: tuple[int, ...]
    max_pages_per_query: int
    min_seconds_between_requests: float
    ignored_labels: tuple[str, ...]


@dataclass(frozen=True)
class EnrichmentConfig:
    min_fans: int  # enrich Bandcamp accounts owned by at least this many fans


@dataclass(frozen=True)
class RegionsConfig:
    target: tuple[str, ...]
    countries: Mapping[str, tuple[str, ...]]

    def region_of(self, country: str | None) -> str:
        """Return the region a country belongs to, ``unknown`` if empty, ``other`` if unlisted."""
        if not country or not country.strip():
            return UNKNOWN_REGION
        wanted = country.strip().casefold()
        for region, names in self.countries.items():
            if any(name.casefold() == wanted for name in names):
                return region
        return OTHER_REGION


@dataclass(frozen=True)
class ScoringConfig:
    weights: Mapping[str, float]  # normalised: sums to 1
    min_fan_overlap: int
    min_scene_releases: int


@dataclass(frozen=True)
class BookingsConfig:
    weights: Mapping[str, float]  # normalised: sums to 1
    suggestion_labels: int  # suggest artists releasing on this many top-ranked labels


@dataclass(frozen=True)
class DigestConfig:
    dashboard_url: str  # linked from the weekly digest ("" for none)
    notify: tuple[str, ...] = ()  # GitHub usernames mentioned so GitHub emails them


@dataclass(frozen=True)
class TrelloConfig:
    board_id: str  # "" disables the sync


@dataclass(frozen=True)
class HttpConfig:
    contact: str | None  # appended to the User-Agent so sites can reach the operator
    cache_ttl_days: float


@dataclass(frozen=True)
class PathsConfig:
    root: Path  # folder of config.yaml (the repository root)
    database: Path
    cache_dir: Path
    export_csv: Path
    inputs: Path  # links added from the dashboard
    tracking: Path  # per-label tracking edited in the dashboard
    events: Path  # bookings: events added from the dashboard
    reference_artists: Path  # bookings: reference artists
    booking_tracking: Path  # bookings: per-promoter/club tracking
    bookings_csv: Path  # bookings ranking export
    pitch_template: Path  # pitch email template edited in the dashboard

    def repo_path(self, path: Path) -> str:
        """``path`` relative to :attr:`root`, with ``/`` separators (for the GitHub store)."""
        return path.relative_to(self.root).as_posix()


@dataclass(frozen=True)
class Config:
    artist: ArtistConfig
    bandcamp: BandcampConfig
    discogs: DiscogsConfig
    enrichment: EnrichmentConfig
    regions: RegionsConfig
    scoring: ScoringConfig
    bookings: BookingsConfig
    digest: DigestConfig
    trello: TrelloConfig
    http: HttpConfig
    paths: PathsConfig
    aliases: Mapping[str, str]  # bandcamp_account -> discogs label name
    tracked_labels: tuple[str, ...] = ()  # label URLs from the inputs file


def load_config(path: str | Path) -> Config:
    """Read, validate and return the configuration stored at ``path``.

    Relative paths in the ``paths`` section resolve against the config file's folder. Links
    added from the dashboard (``paths.inputs``) are merged in: their seed releases follow the
    configured ones and their labels become :attr:`Config.tracked_labels`.
    Raises :class:`ConfigError` with a human-readable message on any problem.
    """
    config_path = Path(path)
    if not config_path.is_file():
        raise ConfigError(f"config file not found: {config_path}")
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {config_path}: {exc}") from exc
    root = _mapping(raw, "config")
    base_dir = config_path.resolve().parent
    paths = _parse_paths(_mapping(root.get("paths"), "paths"), base_dir)
    added = _read_inputs(paths.inputs)
    bandcamp = _parse_bandcamp(_mapping(root.get("bandcamp"), "bandcamp"))
    seeds = tuple(dict.fromkeys((*bandcamp.seed_releases, *(i.url for i in added.seed_releases))))
    return Config(
        artist=_parse_artist(_mapping(root.get("artist"), "artist")),
        bandcamp=replace(bandcamp, seed_releases=seeds),
        discogs=_parse_discogs(_mapping(root.get("discogs"), "discogs")),
        enrichment=_parse_enrichment(_mapping(root.get("enrichment"), "enrichment")),
        regions=_parse_regions(_mapping(root.get("regions"), "regions")),
        scoring=_parse_scoring(_mapping(root.get("scoring"), "scoring")),
        bookings=_parse_bookings(_mapping(root.get("bookings"), "bookings")),
        digest=_parse_digest(_mapping(root.get("digest"), "digest")),
        trello=TrelloConfig(
            board_id=_string(_mapping(root.get("trello"), "trello"), "board_id", "trello", "")
        ),
        http=_parse_http(_mapping(root.get("http"), "http")),
        paths=paths,
        aliases=_parse_aliases(_mapping(root.get("aliases"), "aliases")),
        tracked_labels=tuple(link.url for link in added.tracked_labels),
    )


def _read_inputs(path: Path) -> Inputs:
    if not path.is_file():
        return Inputs()
    try:
        return parse_inputs(path.read_text(encoding="utf-8"))
    except InputsError as exc:
        raise ConfigError(f"{path.name}: {exc}") from exc


def _parse_artist(section: dict[str, Any]) -> ArtistConfig:
    return ArtistConfig(
        name=_string(section, "name", "artist"),
        aliases=_string_list(section, "aliases", "artist"),
        released_on=_string_list(section, "released_on", "artist"),
        city=_string(section, "city", "artist", ""),
        latest_release=_string(section, "latest_release", "artist", ""),
        links=_parse_links(_mapping(section.get("links"), "artist.links")),
    )


def _parse_links(section: dict[str, Any]) -> Mapping[str, str]:
    links = {}
    for name, url in section.items():
        if not isinstance(name, str) or not isinstance(url, str) or not url.startswith("http"):
            raise ConfigError("'artist.links' must map names to http(s) links")
        links[name.strip()] = url.strip()
    return MappingProxyType(links)


def _parse_bandcamp(section: dict[str, Any]) -> BandcampConfig:
    return BandcampConfig(
        seed_releases=_string_list(section, "seed_releases", "bandcamp"),
        extra_fans=_string_list(section, "extra_fans", "bandcamp"),
        max_items_per_fan=_int(section, "max_items_per_fan", "bandcamp", 300, minimum=1),
        min_seconds_between_requests=_float(
            section, "min_seconds_between_requests", "bandcamp", 2.0, minimum=0
        ),
        seed_keywords=_string_list(section, "seed_keywords", "bandcamp"),
    )


def _parse_discogs(section: dict[str, Any]) -> DiscogsConfig:
    years = section.get("years") or []
    if not isinstance(years, list) or not all(_is_int(year) for year in years):
        raise ConfigError("'discogs.years' must be a list of integers")
    return DiscogsConfig(
        genre=_string(section, "genre", "discogs", "Electronic"),
        styles=_string_list(section, "styles", "discogs"),
        years=tuple(years),
        max_pages_per_query=_int(section, "max_pages_per_query", "discogs", 5, minimum=1),
        min_seconds_between_requests=_float(
            section, "min_seconds_between_requests", "discogs", 1.1, minimum=0
        ),
        ignored_labels=_string_list(section, "ignored_labels", "discogs"),
    )


def _parse_enrichment(section: dict[str, Any]) -> EnrichmentConfig:
    return EnrichmentConfig(min_fans=_int(section, "min_fans", "enrichment", 2, minimum=1))


def _parse_regions(section: dict[str, Any]) -> RegionsConfig:
    target = _string_list(section, "target", "regions")
    if not target:
        raise ConfigError("'regions.target' must list at least one region")
    countries = {
        region: _string_list(section, region, "regions") for region in section if region != "target"
    }
    for reserved in (UNKNOWN_REGION, OTHER_REGION):
        if reserved in countries:
            raise ConfigError(f"'regions.{reserved}' is a reserved region name")
    for region in target:
        if not countries.get(region):
            raise ConfigError(f"target region '{region}' has no country list in 'regions'")
    return RegionsConfig(target=target, countries=MappingProxyType(countries))


def _parse_scoring(section: dict[str, Any]) -> ScoringConfig:
    return ScoringConfig(
        weights=_normalised_weights(_mapping(section.get("weights"), "scoring.weights")),
        min_fan_overlap=_int(section, "min_fan_overlap", "scoring", 2, minimum=0),
        min_scene_releases=_int(section, "min_scene_releases", "scoring", 3, minimum=0),
    )


def _normalised_weights(
    raw: dict[str, Any], keys: tuple[str, ...] = WEIGHT_KEYS, where: str = "scoring.weights"
) -> Mapping[str, float]:
    unknown = sorted(set(raw) - set(keys))
    if unknown:
        raise ConfigError(
            f"unknown weight(s) in '{where}': {', '.join(unknown)}; allowed: {', '.join(keys)}"
        )
    weights = {key: _float(raw, key, where, 0.0, minimum=0) for key in keys}
    total = sum(weights.values())
    if total <= 0:
        raise ConfigError(f"'{where}' must sum to more than 0")
    return MappingProxyType({key: value / total for key, value in weights.items()})


def _parse_bookings(section: dict[str, Any]) -> BookingsConfig:
    raw_weights = section.get("weights")
    weights = (
        DEFAULT_BOOKING_WEIGHTS
        if raw_weights is None
        else _normalised_weights(
            _mapping(raw_weights, "bookings.weights"), BOOKING_WEIGHT_KEYS, "bookings.weights"
        )
    )
    return BookingsConfig(
        weights=weights,
        suggestion_labels=_int(section, "suggestion_labels", "bookings", 20, minimum=1),
    )


def _parse_digest(section: dict[str, Any]) -> DigestConfig:
    return DigestConfig(
        dashboard_url=_string(section, "dashboard_url", "digest", ""),
        notify=tuple(name.lstrip("@") for name in _string_list(section, "notify", "digest")),
    )


def _parse_http(section: dict[str, Any]) -> HttpConfig:
    contact = _string(section, "contact", "http", "")
    return HttpConfig(
        contact=contact or None,
        cache_ttl_days=_float(section, "cache_ttl_days", "http", 7.0, minimum=0),
    )


def _parse_paths(section: dict[str, Any], base_dir: Path) -> PathsConfig:
    def resolve(key: str, default: str) -> Path:
        path = Path(_string(section, key, "paths", default)).expanduser()
        return path if path.is_absolute() else (base_dir / path).resolve()

    return PathsConfig(
        root=base_dir,
        database=resolve("database", "data/label_scout.sqlite"),
        cache_dir=resolve("cache_dir", "data/cache"),
        export_csv=resolve("export_csv", "data/labels_ranked.csv"),
        inputs=resolve("inputs", "inputs.yaml"),
        tracking=resolve("tracking", "data/tracking.csv"),
        events=resolve("events", "data/events.csv"),
        reference_artists=resolve("reference_artists", "data/reference_artists.csv"),
        booking_tracking=resolve("booking_tracking", "data/booking_tracking.csv"),
        bookings_csv=resolve("bookings_csv", "data/bookings_ranked.csv"),
        pitch_template=resolve("pitch_template", "data/pitch_template.txt"),
    )


def _parse_aliases(section: dict[str, Any]) -> Mapping[str, str]:
    for account, name in section.items():
        if not isinstance(account, str) or not isinstance(name, str) or not name.strip():
            raise ConfigError("'aliases' must map bandcamp account names to Discogs label names")
    return MappingProxyType({account.strip(): name.strip() for account, name in section.items()})


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"'{where}' must be a mapping")
    return value


def _string(section: dict[str, Any], key: str, where: str, default: str = _MISSING) -> str:
    value = section.get(key)
    if value is None:
        if default is _MISSING:
            raise ConfigError(f"'{where}.{key}' is required")
        return default
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"'{where}.{key}' must be a non-empty string")
    return value.strip()


def _string_list(section: dict[str, Any], key: str, where: str) -> tuple[str, ...]:
    value = section.get(key)
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"'{where}.{key}' must be a list of strings")
    return tuple(item.strip() for item in value if item.strip())


def _int(section: dict[str, Any], key: str, where: str, default: int, *, minimum: int) -> int:
    value = section.get(key, default)
    if not _is_int(value):
        raise ConfigError(f"'{where}.{key}' must be an integer")
    if value < minimum:
        raise ConfigError(f"'{where}.{key}' must be >= {minimum}")
    return value


def _float(
    section: dict[str, Any], key: str, where: str, default: float, *, minimum: float
) -> float:
    value = section.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"'{where}.{key}' must be a number")
    if value < minimum:
        raise ConfigError(f"'{where}.{key}' must be >= {minimum}")
    return float(value)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
