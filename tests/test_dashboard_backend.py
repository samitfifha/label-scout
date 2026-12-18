from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import requests

from label_scout.bookings import STATUS_DISMISSED, STATUS_REFERENCE, BookingsError
from label_scout.config import load_config
from label_scout.dashboard_backend import DashboardBackend, GitHubSettings
from label_scout.inputs import SEED_RELEASES, TRACKED_LABELS, InputsError
from label_scout.pitch import DEFAULT_TEMPLATE
from label_scout.seed_check import SeedGenreWarning
from label_scout.stores import LocalFileStore

PROJECT_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
SEED = "https://lbl.bandcamp.com/album/x"
FIXTURES = Path(__file__).parent / "fixtures"
MINIMAL_PAGE = (FIXTURES / "bandcamp_label_release.html").read_text(encoding="utf-8")
TECHNO_PAGE = '<a class="tag">techno</a><a class="tag">industrial</a>'


@pytest.fixture
def backend(tmp_path: Path) -> DashboardBackend:
    shutil.copy(PROJECT_CONFIG, tmp_path / "config.yaml")
    config = load_config(tmp_path / "config.yaml")
    return DashboardBackend.create(
        config, github=None, user="gisco@example.com", fetch_page=lambda _url: MINIMAL_PAGE
    )


def test_links_are_saved_and_read_back_by_the_config(
    backend: DashboardBackend, tmp_path: Path
) -> None:
    backend.add_link(SEED_RELEASES, SEED + "?from=x", "reference artist")
    backend.add_link(TRACKED_LABELS, "https://www.discogs.com/label/7-X")
    assert [link.url for link in backend.inputs().seed_releases] == [SEED]
    config = load_config(tmp_path / "config.yaml")
    assert SEED in config.bandcamp.seed_releases
    assert config.tracked_labels == ("https://www.discogs.com/label/7",)
    backend.remove_link(SEED_RELEASES, SEED)
    assert backend.inputs().seed_releases == ()


def test_invalid_link_is_refused_and_nothing_saved(
    backend: DashboardBackend, tmp_path: Path
) -> None:
    with pytest.raises(InputsError):
        backend.add_link(SEED_RELEASES, "https://lbl.bandcamp.com/music")
    assert not (tmp_path / "inputs.yaml").exists()


def test_tracking_is_saved(backend: DashboardBackend, tmp_path: Path) -> None:
    backend.save_tracking("welter", "Welter Records", {"status": "sent", "demo_contact": "a@b.c"})
    assert backend.tracking()["welter"]["status"] == "sent"
    assert (tmp_path / "data" / "tracking.csv").is_file()


def test_local_backend_cannot_start_updates(backend: DashboardBackend) -> None:
    assert not backend.hosted
    assert backend.latest_run() is None
    with pytest.raises(RuntimeError):
        backend.start_update()


def test_hosted_backend_uses_github(tmp_path: Path) -> None:
    config = load_config(PROJECT_CONFIG)
    settings = GitHubSettings.from_mapping({"token": "t", "repository": "me/repo"})
    backend = DashboardBackend.create(config, settings, user=None)
    assert backend.hosted
    assert not isinstance(backend._store, LocalFileStore)


@pytest.mark.parametrize("raw", [None, {}, {"token": "t"}, {"repository": "me/repo"}])
def test_incomplete_github_settings(raw: dict[str, str] | None) -> None:
    assert GitHubSettings.from_mapping(raw) is None


def test_github_settings_defaults() -> None:
    settings = GitHubSettings.from_mapping({"token": "t", "repository": "me/repo"})
    assert settings is not None
    assert (settings.branch, settings.workflow) == ("main", "update-data.yml")


EVENT = {
    "date": "2026-05-30",
    "city": "Bucharest",
    "country": "Romania",
    "venue": "Club Guesthouse",
    "promoter": "Sunwaves",
    "lineup": "Raresh; Rhadoo",
}


def test_events_add_import_and_remove(backend: DashboardBackend) -> None:
    assert backend.add_event(EVENT) is True
    assert backend.add_event(EVENT) is False  # duplicate
    csv_text = (
        "date,venue,city,lineup\n"
        "2026-06-01,Fabric,London,Raresh\n"
        "bad,Fabric,London,Raresh\n"
        "2026-05-30,Club Guesthouse,Bucharest,Raresh\n"
    )
    added, duplicates, errors = backend.import_events(csv_text)
    assert (added, duplicates) == (2, 0)  # the last row differs: no promoter in the import
    assert len(errors) == 1 and "line 3" in errors[0]
    events = backend.events()
    assert len(events) == 3
    backend.remove_event(next(iter(events)))
    assert len(backend.events()) == 2


def test_invalid_event_is_refused(backend: DashboardBackend) -> None:
    with pytest.raises(BookingsError):
        backend.add_event(EVENT | {"lineup": ""})
    assert backend.events() == {}


def test_reference_artists(backend: DashboardBackend) -> None:
    backend.set_artist("Raresh", STATUS_REFERENCE, "Romanian minimal")
    backend.set_artist("Somebody", STATUS_DISMISSED)
    assert {a.name: a.status for a in backend.artists().values()} == {
        "Raresh": "reference",
        "Somebody": "dismissed",
    }
    backend.remove_artist("somebody")
    assert set(backend.artists()) == {"raresh"}


def test_booking_tracking(backend: DashboardBackend, tmp_path: Path) -> None:
    backend.save_booking_tracking("promoter:sunwaves", "Sunwaves", {"contact": "@sunwaves"})
    assert backend.booking_tracking()["promoter:sunwaves"]["contact"] == "@sunwaves"
    assert (tmp_path / "data" / "booking_tracking.csv").is_file()


def test_pitch_template(backend: DashboardBackend) -> None:
    assert "${label}" in backend.pitch_template()  # default
    backend.save_pitch_template("Subject: Hi ${label}\nBody")
    assert backend.pitch_template() == "Subject: Hi ${label}\nBody\n"
    backend.save_pitch_template("   ")
    assert backend.pitch_template() == DEFAULT_TEMPLATE


def test_off_style_seed_needs_confirmation(tmp_path: Path) -> None:
    shutil.copy(PROJECT_CONFIG, tmp_path / "config.yaml")
    config = load_config(tmp_path / "config.yaml")
    backend = DashboardBackend.create(config, None, None, fetch_page=lambda _url: TECHNO_PAGE)
    with pytest.raises(SeedGenreWarning, match="techno, industrial"):
        backend.add_link(SEED_RELEASES, SEED)
    assert backend.inputs().seed_releases == ()
    backend.add_link(SEED_RELEASES, SEED, force=True)
    assert [link.url for link in backend.inputs().seed_releases] == [SEED]


def test_unreachable_page_saves_with_a_notice(tmp_path: Path) -> None:
    shutil.copy(PROJECT_CONFIG, tmp_path / "config.yaml")
    config = load_config(tmp_path / "config.yaml")

    def down(_url: str) -> str:
        raise requests.ConnectionError("offline")

    backend = DashboardBackend.create(config, None, None, fetch_page=down)
    notice = backend.add_link(SEED_RELEASES, SEED)
    assert notice is not None and "could not be checked" in notice
    assert len(backend.inputs().seed_releases) == 1
