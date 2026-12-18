from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from label_scout.config import WEIGHT_KEYS, ConfigError, load_config

PROJECT_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def minimal_config() -> dict[str, Any]:
    return {
        "artist": {"name": "Gisco", "released_on": ["organicsociety"]},
        "regions": {"target": ["europe"], "europe": ["Germany", "Romania"]},
        "scoring": {"weights": {"fan_overlap": 2, "region": 2}},
    }


def write_config(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_project_config_is_valid() -> None:
    config = load_config(PROJECT_CONFIG)
    assert config.artist.name == "Gisco"
    assert config.artist.aliases == ("Dixmount",)
    assert config.discogs.years == (2024, 2025, 2026)
    assert config.regions.target == ("europe", "mena")
    assert config.http.contact == "https://github.com/samitfifha/label-scout"
    assert list(config.artist.links) == ["Bandcamp", "Spotify"]
    assert config.artist.city == "Tunis"
    assert sum(config.scoring.weights.values()) == pytest.approx(1.0)
    assert config.paths.database == PROJECT_CONFIG.parent / "data" / "label_scout.sqlite"


def test_defaults_are_applied(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, minimal_config()))
    assert config.bandcamp.max_items_per_fan == 300
    assert config.bandcamp.min_seconds_between_requests == 2.0
    assert config.discogs.genre == "Electronic"
    assert config.scoring.min_fan_overlap == 2
    assert config.scoring.min_scene_releases == 3
    assert config.enrichment.min_fans == 2
    assert dict(config.aliases) == {}
    assert config.http.contact is None
    assert config.http.cache_ttl_days == 7.0


def test_weights_are_normalised_and_missing_keys_are_zero(tmp_path: Path) -> None:
    weights = load_config(write_config(tmp_path, minimal_config())).scoring.weights
    assert set(weights) == set(WEIGHT_KEYS)
    assert weights["fan_overlap"] == pytest.approx(0.5)
    assert weights["region"] == pytest.approx(0.5)
    assert weights["openness"] == 0.0


def test_relative_paths_resolve_against_config_folder(tmp_path: Path) -> None:
    data = minimal_config() | {"paths": {"database": "db/x.sqlite"}}
    config = load_config(write_config(tmp_path, data))
    assert config.paths.database == (tmp_path / "db" / "x.sqlite").resolve()
    assert config.paths.cache_dir == (tmp_path / "data" / "cache").resolve()


def test_absolute_paths_are_kept(tmp_path: Path) -> None:
    absolute = tmp_path / "elsewhere" / "out.csv"
    data = minimal_config() | {"paths": {"export_csv": str(absolute)}}
    assert load_config(write_config(tmp_path, data)).paths.export_csv == absolute


def test_region_of(tmp_path: Path) -> None:
    regions = load_config(PROJECT_CONFIG).regions
    assert regions.region_of("Romania") == "europe"
    assert regions.region_of("tunisia") == "mena"
    assert regions.region_of("US") == "other"
    assert regions.region_of(None) == "unknown"
    assert regions.region_of("  ") == "unknown"


def test_aliases_are_loaded(tmp_path: Path) -> None:
    data = minimal_config() | {"aliases": {"nsm": "Nihil Sine Musica"}}
    assert dict(load_config(write_config(tmp_path, data)).aliases) == {"nsm": "Nihil Sine Musica"}


def _broken(**changes: Any) -> dict[str, Any]:
    data = minimal_config()
    for dotted, value in changes.items():
        section, key = dotted.split("__")
        data.setdefault(section, {})[key] = value
    return data


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_broken(artist__name=None), "artist.name"),
        (_broken(artist__name="  "), "artist.name"),
        (_broken(regions__target=[]), "regions.target"),
        (_broken(regions__target=["europe", "mena"]), "mena"),
        (_broken(regions__unknown=["X"]), "reserved"),
        (_broken(scoring__weights={"fan_overlap": 1, "popularity": 1}), "popularity"),
        (_broken(bookings__weights={"affinity": 1, "fame": 1}), "fame"),
        (_broken(bookings__weights={"affinity": 0}), "bookings.weights"),
        (_broken(bookings__suggestion_labels=0), "suggestion_labels"),
        (_broken(artist__links={"Spotify": "not a link"}), "artist.links"),
        (_broken(scoring__weights={"fan_overlap": -1, "region": 2}), ">= 0"),
        (_broken(scoring__weights={"fan_overlap": 0}), "sum"),
        (_broken(scoring__weights={"fan_overlap": "high"}), "number"),
        (_broken(bandcamp__max_items_per_fan=0), "max_items_per_fan"),
        (_broken(enrichment__min_fans=0), "enrichment.min_fans"),
        (_broken(bandcamp__max_items_per_fan=2.5), "integer"),
        (_broken(bandcamp__seed_releases="https://x.bandcamp.com"), "list of strings"),
        (_broken(discogs__years=["2025"]), "discogs.years"),
        (_broken(aliases__nsm=None), "aliases"),
    ],
)
def test_invalid_config_raises(tmp_path: Path, data: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(write_config(tmp_path, data))


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml")


def test_invalid_yaml_raises(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("artist: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid YAML"):
        load_config(path)


def test_config_is_immutable() -> None:
    config = load_config(PROJECT_CONFIG)
    with pytest.raises(AttributeError):
        config.artist.name = "Other"  # type: ignore[misc]
    with pytest.raises(TypeError):
        config.scoring.weights["region"] = 1.0  # type: ignore[index]


def test_inputs_file_adds_seeds_and_tracked_labels(tmp_path: Path) -> None:
    seed = "https://lbl.bandcamp.com/album/x"
    data = minimal_config() | {"bandcamp": {"seed_releases": [seed]}}
    (tmp_path / "inputs.yaml").write_text(
        "seed_releases:\n"
        f"  - url: {seed}\n"
        "  - url: https://other.bandcamp.com/album/y\n"
        "tracked_labels:\n"
        "  - url: https://www.discogs.com/label/42\n",
        encoding="utf-8",
    )
    config = load_config(write_config(tmp_path, data))
    assert config.bandcamp.seed_releases == (seed, "https://other.bandcamp.com/album/y")
    assert config.tracked_labels == ("https://www.discogs.com/label/42",)
    assert config.paths.repo_path(config.paths.tracking) == "data/tracking.csv"


def test_invalid_inputs_file_is_a_config_error(tmp_path: Path) -> None:
    (tmp_path / "inputs.yaml").write_text("seed_releases: nope\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"inputs\.yaml"):
        load_config(write_config(tmp_path, minimal_config()))


def test_booking_defaults(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, minimal_config()))
    assert config.bookings.weights["affinity"] == pytest.approx(0.45)
    assert sum(config.bookings.weights.values()) == pytest.approx(1.0)
    assert config.bookings.suggestion_labels == 20
    assert config.paths.repo_path(config.paths.events) == "data/events.csv"
