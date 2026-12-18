"""What the dashboard does besides displaying: links, tracking and updates (no Streamlit).

Hosted, files are saved through GitHub and the update workflow can be started; locally,
files are saved next to ``config.yaml`` and updates are run with ``label-scout run``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone

import requests

from label_scout import __version__
from label_scout.bookings import (
    Event,
    ReferenceArtist,
    add_events,
    dump_artists,
    dump_events,
    import_events_csv,
    make_event,
    parse_artists,
    parse_events,
    remove_artist,
    set_artist,
)
from label_scout.config import Config, PathsConfig
from label_scout.github_api import GitHubClient, GitHubFileStore, UpdateWorkflow, WorkflowRun
from label_scout.inputs import (
    SEED_RELEASES,
    InputLink,
    Inputs,
    add_link,
    dump_inputs,
    parse_inputs,
    remove_link,
    validate_link,
)
from label_scout.pitch import DEFAULT_TEMPLATE
from label_scout.seed_check import SeedGenreWarning, check_tags, parse_release_tags
from label_scout.stores import FileStore, LocalFileStore, update_file
from label_scout.tracking import (
    BOOKING_TRACKING,
    LABEL_TRACKING,
    Row,
    TrackingSchema,
    dump_tracking,
    parse_tracking,
    set_tracking,
)

PAGE_TIMEOUT_SECONDS = 15
DEFAULT_BRANCH = "main"
DEFAULT_WORKFLOW = "update-data.yml"
KIND_LABELS = {"seed_releases": "seed release", "tracked_labels": "tracked label"}


@dataclass(frozen=True)
class GitHubSettings:
    """The ``[github]`` section of the Streamlit secrets."""

    token: str
    repository: str  # owner/name
    branch: str = DEFAULT_BRANCH
    workflow: str = DEFAULT_WORKFLOW

    @classmethod
    def from_mapping(cls, raw: Mapping[str, str] | None) -> GitHubSettings | None:
        """Build settings from the secrets section, or ``None`` when absent or incomplete."""
        if not raw or not raw.get("token") or not raw.get("repository"):
            return None
        return cls(
            token=str(raw["token"]),
            repository=str(raw["repository"]),
            branch=str(raw.get("branch") or DEFAULT_BRANCH),
            workflow=str(raw.get("workflow") or DEFAULT_WORKFLOW),
        )


class DashboardBackend:
    """Reads and saves the dashboard's files, and starts updates when hosted."""

    def __init__(
        self,
        store: FileStore,
        paths: PathsConfig,
        workflow: UpdateWorkflow | None = None,
        user: str | None = None,
        *,
        seed_keywords: Sequence[str] = (),
        fetch_page: Callable[[str], str] | None = None,
    ) -> None:
        self._store = store
        self._seed_keywords = tuple(seed_keywords)
        self._fetch_page = fetch_page or fetch_page_text
        self._inputs_path = paths.repo_path(paths.inputs)
        self._tracking_path = paths.repo_path(paths.tracking)
        self._events_path = paths.repo_path(paths.events)
        self._artists_path = paths.repo_path(paths.reference_artists)
        self._booking_tracking_path = paths.repo_path(paths.booking_tracking)
        self._pitch_path = paths.repo_path(paths.pitch_template)
        self.workflow = workflow
        self._user = user

    @classmethod
    def create(
        cls,
        config: Config,
        github: GitHubSettings | None,
        user: str | None,
        fetch_page: Callable[[str], str] | None = None,
    ) -> DashboardBackend:
        """GitHub-backed when ``github`` settings are given, local files otherwise."""
        keywords = (*config.discogs.styles, *config.bandcamp.seed_keywords)
        paths = config.paths
        if github is None:
            return cls(
                LocalFileStore(paths.root),
                paths,
                user=user,
                seed_keywords=keywords,
                fetch_page=fetch_page,
            )
        client = GitHubClient(github.repository, github.token)
        return cls(
            GitHubFileStore(client, github.branch),
            paths,
            UpdateWorkflow(client, github.workflow, github.branch),
            user,
            seed_keywords=keywords,
            fetch_page=fetch_page,
        )

    @property
    def hosted(self) -> bool:
        """True when saving to GitHub (and updates can be started from the dashboard)."""
        return self.workflow is not None

    # --- links ---------------------------------------------------------------------------

    def inputs(self) -> Inputs:
        """Current links (latest saved version)."""
        return parse_inputs(self._store.read(self._inputs_path).text)

    def add_link(self, kind: str, url: str, note: str = "", *, force: bool = False) -> str | None:
        """Validate and save a new link; raises ``InputsError`` with a user-facing message.

        A seed whose Bandcamp tags match none of the artist's styles raises
        :class:`SeedGenreWarning` unless ``force``. Returns a notice when the tags could not
        be checked (the link is saved anyway).
        """
        link = InputLink(url=url, note=note.strip(), added_at=date.today().isoformat())
        notice = None
        if kind == SEED_RELEASES and not force:
            notice = self._check_seed(validate_link(kind, url))

        def change(text: str | None) -> str:
            return dump_inputs(add_link(parse_inputs(text), kind, link))

        update_file(
            self._store, self._inputs_path, change, self._message(f"add {KIND_LABELS[kind]}", url)
        )
        return notice

    def _check_seed(self, url: str) -> str | None:
        """Raise if the release is off-style; a notice if its page could not be read."""
        try:
            html = self._fetch_page(url)
        except requests.RequestException as exc:
            return f"Saved, but the genre could not be checked ({exc.__class__.__name__})."
        check = check_tags(parse_release_tags(html), self._seed_keywords)
        if not check.ok:
            raise SeedGenreWarning(check)
        return None

    def remove_link(self, kind: str, url: str) -> None:
        """Remove a link (no-op if already gone)."""

        def change(text: str | None) -> str:
            return dump_inputs(remove_link(parse_inputs(text), kind, url))

        update_file(
            self._store,
            self._inputs_path,
            change,
            self._message(f"remove {KIND_LABELS[kind]}", url),
        )

    # --- tracking ------------------------------------------------------------------------

    def tracking(self) -> dict[str, Row]:
        """Current tracking rows by label key."""
        return parse_tracking(self._store.read(self._tracking_path).text)

    def save_tracking(self, key: str, label: str, values: Mapping[str, str]) -> None:
        """Save one label's tracking values (an all-empty form removes its row)."""
        self._save_tracking(self._tracking_path, key, label, values)

    def booking_tracking(self) -> dict[str, Row]:
        """Current tracking rows by promoter/club key."""
        return parse_tracking(self._store.read(self._booking_tracking_path).text, BOOKING_TRACKING)

    def save_booking_tracking(self, key: str, name: str, values: Mapping[str, str]) -> None:
        """Save one promoter's or club's tracking values."""
        self._save_tracking(self._booking_tracking_path, key, name, values, BOOKING_TRACKING)

    def _save_tracking(
        self,
        path: str,
        key: str,
        name: str,
        values: Mapping[str, str],
        schema: TrackingSchema = LABEL_TRACKING,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        def change(text: str | None) -> str:
            rows = set_tracking(parse_tracking(text, schema), key, name, values, now, schema)
            return dump_tracking(rows, schema)

        update_file(self._store, path, change, self._message("track", name))

    # --- pitch ---------------------------------------------------------------------------

    def pitch_template(self) -> str:
        """The saved pitch template, or the default one."""
        return self._store.read(self._pitch_path).text or DEFAULT_TEMPLATE

    def save_pitch_template(self, text: str) -> None:
        """Save the pitch template (an empty text restores the default)."""
        content = text.strip() + "\n" if text.strip() else DEFAULT_TEMPLATE
        update_file(
            self._store, self._pitch_path, lambda _old: content, self._message("edit pitch", "")
        )

    # --- bookings ------------------------------------------------------------------------

    def events(self) -> dict[str, Event]:
        """Current events by id."""
        return parse_events(self._store.read(self._events_path).text)

    def add_event(self, fields: Mapping[str, str]) -> bool:
        """Validate and save one event; ``False`` if it was already there."""
        event = make_event(fields, added_at=date.today().isoformat())
        added, _duplicates = self._merge_events([event], f"add event {event.date}")
        return added == 1

    def import_events(self, text: str) -> tuple[int, int, tuple[str, ...]]:
        """Import a CSV file; returns ``(added, duplicates, row errors)``."""
        result = import_events_csv(text, added_at=date.today().isoformat())
        if not result.events:
            return 0, 0, result.errors
        added, duplicates = self._merge_events(result.events, f"import {len(result.events)} events")
        return added, duplicates, result.errors

    def remove_event(self, event_id: str) -> None:
        """Delete an event (no-op if already gone)."""

        def change(text: str | None) -> str:
            events = parse_events(text)
            events.pop(event_id, None)
            return dump_events(events)

        update_file(self._store, self._events_path, change, self._message("remove event", event_id))

    def _merge_events(self, new: list[Event], action: str) -> tuple[int, int]:
        counts = (0, 0)

        def change(text: str | None) -> str:
            nonlocal counts
            merged, added, duplicates = add_events(parse_events(text), new)
            counts = (added, duplicates)
            return dump_events(merged)

        update_file(self._store, self._events_path, change, self._message(action, ""))
        return counts

    def artists(self) -> dict[str, ReferenceArtist]:
        """Reference artists and dismissed suggestions by key."""
        return parse_artists(self._store.read(self._artists_path).text)

    def set_artist(self, name: str, status: str, note: str = "") -> None:
        """Confirm (``reference``) or dismiss an artist."""
        artist = ReferenceArtist(name.strip(), status, note.strip(), date.today().isoformat())

        def change(text: str | None) -> str:
            return dump_artists(set_artist(parse_artists(text), artist))

        update_file(self._store, self._artists_path, change, self._message(status, artist.name))

    def remove_artist(self, key: str) -> None:
        """Forget an artist (it can be suggested again)."""

        def change(text: str | None) -> str:
            return dump_artists(remove_artist(parse_artists(text), key))

        update_file(self._store, self._artists_path, change, self._message("forget artist", key))

    # --- updates -------------------------------------------------------------------------

    def latest_run(self) -> WorkflowRun | None:
        """Latest update run, or ``None`` when not hosted or never run."""
        return self.workflow.latest_run() if self.workflow else None

    def start_update(self) -> None:
        """Start the update workflow (hosted only)."""
        if self.workflow is None:
            raise RuntimeError("updates can only be started from the hosted dashboard")
        self.workflow.start()

    def _message(self, action: str, subject: str) -> str:
        author = f" ({self._user})" if self._user else ""
        return f"Dashboard: {action} {subject}".rstrip() + author


def fetch_page_text(url: str) -> str:
    """Download one public page (used to read a seed's tags)."""
    response = requests.get(
        url,
        headers={"User-Agent": f"LabelScout/{__version__} (dashboard)"},
        timeout=PAGE_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.text
