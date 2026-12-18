"""Streamlit dashboard: explore the ranking, add links, track labels, start updates.

The ranking is read from SQLite only; the dashboard never scrapes. Links and tracking are
saved through :mod:`label_scout.dashboard_backend` (GitHub when hosted, local files otherwise).

Run locally:  streamlit run src/label_scout/dashboard.py -- --config config.yaml
Hosted: add a ``[github]`` section to the app's secrets (see the README).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import altair as alt
import pandas as pd
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

from label_scout import storage
from label_scout.aggregate import LabelGroups, demo_contacts, is_scene_release
from label_scout.config import OTHER_REGION, UNKNOWN_REGION, Config, ConfigError, load_config
from label_scout.dashboard_backend import DashboardBackend, GitHubSettings
from label_scout.dashboard_bookings import clear_caches as clear_booking_caches
from label_scout.dashboard_bookings import load_booking_tracking, render_bookings
from label_scout.dashboard_common import option_index
from label_scout.dates import iso_or_empty, parse_iso_date
from label_scout.export import discogs_search_url
from label_scout.followups import followups
from label_scout.history import WhatsNew, whats_new
from label_scout.inputs import SEED_RELEASES, TRACKED_LABELS, Inputs, InputsError
from label_scout.models import BandcampItem, DiscogsLabel, LabelScore, TrackedLabel
from label_scout.pitch import mailto_url, pitch_context
from label_scout.pitch import render_pitch as build_pitch
from label_scout.ranking import (
    SOURCE_FILTERS,
    RankingFilters,
    filter_scores,
    load_groups,
    rank_groups,
)
from label_scout.seed_check import SeedGenreWarning
from label_scout.stores import StoreError
from label_scout.tracking import POLICY_OPTIONS, STATUS_OPTIONS, Row

TOP_CHART = 20
BAR_COLORS = {"light": "#2a78d6", "dark": "#3987e5"}  # single series: one hue per theme
BAR_THICKNESS = 16
ROW_HEIGHT = 26
SAVED_FILES_TTL = 60  # seconds before re-reading links/tracking saved by someone else
RUN_STATUS_TTL = 20
COMPONENT_LABELS = {
    "fan_overlap": "Fan overlap",
    "scene_activity": "Scene activity",
    "openness": "Openness",
    "recency": "Recency",
    "region": "Region fit",
}
REGION_LABELS = {"mena": "MENA"}
SOURCE_LABELS = {
    "any": "Any",
    "bandcamp": "On Bandcamp",
    "discogs": "On Discogs",
    "both": "On both",
}
NO_STATUS = ""
TRACKED_MARK = "★"


@dataclass(frozen=True)
class RankingData:
    """Everything read from the database for one render."""

    scores: list[LabelScore]
    groups: LabelGroups
    updated: str | None
    tracked: list[TrackedLabel]
    fans_per_seed: dict[str, int]
    news: WhatsNew


# --- data loading ------------------------------------------------------------------------


@st.cache_data(show_spinner="Scoring labels...")
def load_ranking(config_path: str, database_mtime: float) -> RankingData:
    """Score the stored data; cached until the database file changes (``database_mtime``)."""
    del database_mtime  # only part of the cache key
    config = load_config(config_path)
    with closing(storage.connect_read_only(config.paths.database)) as connection:
        groups = load_groups(connection, config)
        return RankingData(
            scores=rank_groups(groups, config, current_year=date.today().year),
            groups=groups,
            updated=storage.last_update(connection),
            tracked=storage.load_tracked_labels(connection),
            fans_per_seed=storage.fans_per_seed(connection),
            news=whats_new(connection, groups, config),
        )


@st.cache_resource
def get_backend(config_path: str) -> DashboardBackend:
    """One backend per app process (GitHub when the secrets provide a token)."""
    config = load_config(config_path)
    return DashboardBackend.create(config, github_settings(), current_user())


def github_settings() -> GitHubSettings | None:
    try:
        return GitHubSettings.from_mapping(st.secrets.get("github"))
    except StreamlitSecretNotFoundError:
        return None


def current_user() -> str | None:
    """Email of the signed-in viewer (private Streamlit Cloud apps), if any."""
    return st.user.get("email")


@st.cache_data(ttl=SAVED_FILES_TTL, show_spinner=False)
def load_tracking(config_path: str) -> dict[str, Row]:
    return get_backend(config_path).tracking()


@st.cache_data(ttl=SAVED_FILES_TTL, show_spinner=False)
def load_inputs(config_path: str) -> Inputs:
    return get_backend(config_path).inputs()


def refresh_saved_files() -> None:
    """Forget cached links/tracking so the next render shows what was just saved."""
    load_tracking.clear()
    load_inputs.clear()
    clear_booking_caches()


# --- page ----------------------------------------------------------------------------------


def main(config_path: Path) -> None:
    """Render the dashboard for the configuration at ``config_path``."""
    st.set_page_config(page_title="Label Scout", page_icon=":material/album:", layout="wide")
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        st.error(f"Configuration error: {exc}")
        st.stop()

    st.title("Label Scout")
    key = str(config_path)
    backend = get_backend(key)
    database = config.paths.database
    data = load_ranking(key, database.stat().st_mtime) if database.is_file() else None
    try:
        tracking = load_tracking(key)
    except StoreError as exc:
        st.error(f"Could not read the tracking file: {exc}")
        tracking = {}

    week_tab, ranking_tab, links_tab, bookings_tab, update_tab = st.tabs(
        ["This week", "Ranking", "Add links", "Bookings", "Update"]
    )
    with week_tab:
        render_week(data, tracking, backend, key)
    with ranking_tab:
        if data is None:
            st.info("No data yet: add links, then start an update.")
        else:
            render_ranking(config, data, tracking, backend, key)
    with links_tab:
        render_links(config, data, backend, key)
    with bookings_tab:
        render_bookings(
            config, backend, key, data.scores if data else [], data.groups if data else None
        )
    with update_tab:
        render_update(backend, data)


# --- this week tab -------------------------------------------------------------------------


def render_week(
    data: RankingData | None, tracking: Mapping[str, Row], backend: DashboardBackend, key: str
) -> None:
    """Follow-ups due and what changed since the previous update."""
    try:
        booking_tracking = load_booking_tracking(backend, key)
    except StoreError as exc:
        st.error(f"Could not read the bookings tracking: {exc}")
        booking_tracking = {}
    due = followups(tracking, booking_tracking, today=date.today())
    st.subheader(f"To follow up ({len(due)})")
    if not due:
        st.success("Nothing to follow up. Set follow-up dates in the tracking forms.")
    for item in due:
        icon = ":material/alarm:" if item.overdue else ":material/event_upcoming:"
        kind = {"label": "label", "promoter": "promoter", "venue": "club"}.get(item.kind, item.kind)
        contact = f" · {item.contact}" if item.contact else ""
        st.markdown(f"{icon} **{item.name}** ({kind}{contact}): {item.reason}")
    if data is None:
        return
    news = data.news
    st.subheader("What's new")
    if news.since is None:
        st.info("Changes show from the second update on (each update is compared to the last).")
        return
    st.caption(f"Since the update of {news.since}.")
    if not news.entered_top and not news.new_releases:
        st.write("No change in the top labels.")
    for change in news.entered_top:
        before = f"was #{change.previous_rank}" if change.previous_rank else "new in the ranking"
        st.markdown(
            f":material/trending_up: **{change.name}** entered the top at #{change.rank} ({before})"
        )
    for release in news.new_releases:
        year = f" ({release.year})" if release.year else ""
        url = f"https://www.discogs.com/release/{release.release_id}"
        st.markdown(f":material/album: New on **{release.label}**: [{release.title}{year}]({url})")


# --- ranking tab ---------------------------------------------------------------------------


def render_ranking(
    config: Config,
    data: RankingData,
    tracking: Mapping[str, Row],
    backend: DashboardBackend,
    key: str,
) -> None:
    st.caption(
        f"Labels for {config.artist.name}, ranked from Bandcamp fan overlap and Discogs "
        f"scene data. Data updated {data.updated[:10] if data.updated else 'never'}."
    )
    statuses = {label_key: row.get("status", "") for label_key, row in tracking.items()}
    shown = filter_scores(data.scores, sidebar_filters(config), statuses)
    render_kpis(data.scores, shown, config)
    if not shown:
        st.warning("No label matches these filters.")
        return
    selected = render_table(shown, statuses)
    render_chart(shown[:TOP_CHART])
    render_detail(selected, data.groups, config, tracking.get(selected.signals.key, {}))
    contacts = demo_contacts(data.groups)
    current = tracking.get(selected.signals.key, {})
    render_tracking_form(selected, current, backend, contacts.get(selected.signals.key, ""))
    recipient = current.get("demo_contact") or contacts.get(selected.signals.key, "")
    render_pitch(selected, data.groups, config, backend, key, recipient)


def sidebar_filters(config: Config) -> RankingFilters:
    """Draw the sidebar filters and return the current selection."""
    sidebar = st.sidebar
    sidebar.header("Label filters")
    sidebar.caption("They apply to the Ranking tab.")
    search = sidebar.text_input("Search", placeholder="Label name")
    region_options = [*config.regions.target, UNKNOWN_REGION, OTHER_REGION]
    regions = sidebar.multiselect(
        "Region", region_options, default=list(config.regions.target), format_func=region_label
    )
    min_score = sidebar.slider("Minimum score", 0, 100, 0)
    source = sidebar.radio(
        "Source", SOURCE_FILTERS, format_func=SOURCE_LABELS.__getitem__, horizontal=True
    )
    statuses = sidebar.multiselect("Status", STATUS_OPTIONS, format_func=status_label)
    tracked_only = sidebar.toggle(f"{TRACKED_MARK} Tracked labels only", value=False)
    hide_released = sidebar.toggle(
        "Hide labels already released on", value=False, help=", ".join(config.artist.released_on)
    )
    return RankingFilters(
        regions=frozenset(regions),
        min_score=float(min_score),
        source=source,
        hide_already_released=hide_released,
        search=search,
        tracked_only=tracked_only,
        statuses=frozenset(statuses),
    )


def region_label(region: str) -> str:
    """Display name of a region (acronyms stay upper case)."""
    return REGION_LABELS.get(region, region.title())


def status_label(status: str) -> str:
    return status or "(no status)"


def render_kpis(scores: Sequence[LabelScore], shown: Sequence[LabelScore], config: Config) -> None:
    """KPI row: labels found, in target regions, on both platforms."""
    targets = set(config.regions.target)
    total, in_target, both = st.columns(3)
    total.metric("Labels shown", len(shown), help=f"{len(scores)} labels ranked in total")
    in_target.metric("In target regions", sum(s.signals.region in targets for s in shown))
    both.metric("On Bandcamp and Discogs", sum(len(s.signals.sources) == 2 for s in shown))


def ranking_frame(scores: Sequence[LabelScore], statuses: Mapping[str, str]) -> pd.DataFrame:
    """Table rows for the ranking."""
    rows = []
    for rank, entry in enumerate(scores, start=1):
        s = entry.signals
        rows.append(
            {
                "rank": rank,
                "label": f"{TRACKED_MARK} {s.display_name}" if s.tracked else s.display_name,
                "score": entry.score,
                "status": statuses.get(s.key, NO_STATUS),
                "fans": s.fan_overlap,
                "scene releases": s.scene_releases,
                "artists": s.distinct_artists,
                "last year": s.last_year,
                "country": s.country,
                "region": s.region,
                "sources": " + ".join(s.sources),
                "released on": s.already_released,
                "bandcamp": f"https://{s.bandcamp_account}.bandcamp.com"
                if s.bandcamp_account
                else None,
                "discogs": discogs_search_url(s.discogs_name or s.display_name),
            }
        )
    return pd.DataFrame(rows)


def render_table(scores: Sequence[LabelScore], statuses: Mapping[str, str]) -> LabelScore:
    """Ranked, sortable table; returns the selected label (first row by default)."""
    st.subheader("Ranking")
    event = st.dataframe(
        ranking_frame(scores, statuses),
        hide_index=True,
        use_container_width=True,
        on_select="rerun",
        selection_mode="single-row",
        column_config={
            "rank": st.column_config.NumberColumn("#", width="small"),
            "score": st.column_config.ProgressColumn(
                "Score", min_value=0, max_value=100, format="%.1f"
            ),
            "last year": st.column_config.NumberColumn(format="%d"),
            "released on": st.column_config.CheckboxColumn("Released on"),
            "bandcamp": st.column_config.LinkColumn("Bandcamp", display_text="open"),
            "discogs": st.column_config.LinkColumn("Discogs", display_text="search"),
        },
    )
    rows = event.selection.rows
    if not rows:
        st.caption("Select a row to see and track that label (showing the top one).")
    return scores[rows[0]] if rows else scores[0]


def render_chart(scores: Sequence[LabelScore]) -> None:
    """Horizontal bars of the top scores, one hue, value at the bar tip, tooltip on hover."""
    st.subheader(f"Top {len(scores)} scores")
    frame = pd.DataFrame(
        {
            "label": [s.signals.display_name for s in scores],
            "score": [s.score for s in scores],
            "fans": [s.signals.fan_overlap for s in scores],
            "scene releases": [s.signals.scene_releases for s in scores],
            "region": [s.signals.region for s in scores],
        }
    )
    theme = getattr(getattr(st.context, "theme", None), "type", None) or "light"
    base = alt.Chart(frame).encode(
        y=alt.Y("label:N", sort=None, title=None, axis=alt.Axis(labelLimit=220)),
        x=alt.X("score:Q", scale=alt.Scale(domain=[0, 100]), title="Score (0-100)"),
    )
    bars = base.mark_bar(
        size=BAR_THICKNESS, cornerRadiusEnd=4, color=BAR_COLORS.get(theme, BAR_COLORS["light"])
    ).encode(
        tooltip=[
            alt.Tooltip("label:N", title="Label"),
            alt.Tooltip("score:Q", title="Score", format=".1f"),
            alt.Tooltip("fans:Q", title="Fans"),
            alt.Tooltip("scene releases:Q", title="Scene releases"),
            alt.Tooltip("region:N", title="Region"),
        ]
    )
    values = base.mark_text(align="left", dx=4).encode(text=alt.Text("score:Q", format=".1f"))
    chart = (bars + values).properties(height=ROW_HEIGHT * len(frame))
    st.altair_chart(chart, use_container_width=True)


def render_detail(
    selected: LabelScore, groups: LabelGroups, config: Config, tracking: Mapping[str, str]
) -> None:
    """Score breakdown, fans' Bandcamp items and Discogs releases of the selected label."""
    s = selected.signals
    marker = f"{TRACKED_MARK} " if s.tracked else ""
    st.subheader(f"{marker}{s.display_name} - {selected.score:.1f}")
    facts = [s.country or "country unknown", region_label(s.region), " + ".join(s.sources)]
    if s.already_released:
        facts.append(f"{config.artist.name} already released here")
    if tracking.get("status"):
        facts.append(f"status: {tracking['status']}")
    st.caption(" | ".join(facts))
    render_discogs_page(groups.discogs_labels.get(s.key))

    st.markdown("**Score breakdown** (each component from 0 to 1, then weighted)")
    for column, (component, label) in zip(
        st.columns(len(COMPONENT_LABELS)), COMPONENT_LABELS.items(), strict=True
    ):
        value = selected.breakdown[component]
        weight = config.scoring.weights[component]
        column.metric(label, f"{value:.2f}", help=f"weight {weight:.0%}")
        column.progress(value)

    items_tab, releases_tab = st.tabs(["Bandcamp items owned by fans", "Discogs releases"])
    with items_tab:
        render_items(groups.bandcamp.get(s.key, []))
    with releases_tab:
        render_releases(selected, groups, config)


def render_items(items: Sequence[BandcampItem]) -> None:
    """Items of the label owned by the seed's supporters, most shared first."""
    if not items:
        st.info("None of the supporters own a release of this label on Bandcamp.")
        return
    frame = (
        pd.DataFrame(
            [
                {
                    "release": i.item_title,
                    "artist": i.band_name,
                    "type": i.item_type,
                    "url": i.item_url,
                    "fan": i.username,
                }
                for i in items
            ]
        )
        .groupby(["url", "release", "artist", "type"], dropna=False, as_index=False)
        .agg(fans=("fan", "nunique"))
        .sort_values(["fans", "release"], ascending=[False, True])
    )
    st.dataframe(
        frame[["release", "artist", "type", "fans", "url"]],
        hide_index=True,
        use_container_width=True,
        column_config={"url": st.column_config.LinkColumn("Link", display_text="open")},
    )


def render_releases(selected: LabelScore, groups: LabelGroups, config: Config) -> None:
    """Discogs releases of the label inside the configured styles and years."""
    releases = groups.discogs.get(selected.signals.key, [])
    in_window = [r for r in releases if is_scene_release(r, config.discogs)]
    st.caption(
        f"{len(in_window)} releases in {', '.join(config.discogs.styles)} for "
        f"{', '.join(map(str, config.discogs.years))} (out of {len(releases)} known)."
    )
    if not in_window:
        return
    frame = pd.DataFrame(
        [
            {
                "year": r.year,
                "artist": r.artist,
                "title": r.title,
                "catno": r.catno,
                "country": r.country,
                "styles": ", ".join(r.styles),
                "discogs": f"https://www.discogs.com/release/{r.release_id}",
            }
            for r in sorted(in_window, key=lambda r: (-(r.year or 0), r.artist or ""))
        ]
    )
    st.dataframe(
        frame,
        hide_index=True,
        use_container_width=True,
        column_config={
            "year": st.column_config.NumberColumn(format="%d"),
            "discogs": st.column_config.LinkColumn("Discogs", display_text="open"),
        },
    )


def render_discogs_page(page: DiscogsLabel | None) -> None:
    """Contact and links from the label's Discogs page, when known."""
    if page is None:
        return
    lines = []
    if page.contact_info:
        lines.append(f"**Contact (Discogs):** {page.contact_info}")
    links = " · ".join(f"[{_link_label(url)}]({url})" for url in page.urls[:6])
    discogs = f"https://www.discogs.com/label/{page.label_id}"
    lines.append(f"**Links:** [Discogs]({discogs})" + (f" · {links}" if links else ""))
    st.markdown("  \n".join(lines))


@st.cache_data(ttl=SAVED_FILES_TTL, show_spinner=False)
def load_pitch_template(config_path: str) -> str:
    return get_backend(config_path).pitch_template()


def render_pitch(
    selected: LabelScore,
    groups: LabelGroups,
    config: Config,
    backend: DashboardBackend,
    key: str,
    recipient: str,
) -> None:
    """The pitch email for the selected label, and the shared template editor."""
    with st.expander(":material/mail: Pitch email", expanded=False):
        try:
            template = load_pitch_template(key)
        except StoreError as exc:
            st.error(f"Could not read the template: {exc}")
            return
        email = build_pitch(template, pitch_context(selected.signals, groups, config))
        st.caption("Subject")
        st.code(email.subject, language=None, wrap_lines=True)
        st.caption("Message")
        st.code(email.body, language=None, wrap_lines=True)
        if recipient:
            st.link_button(
                f"Open in my email app ({recipient.split(',')[0]})",
                mailto_url(recipient, email),
                icon=":material/send:",
            )
        else:
            st.caption("No demo contact yet: fill it in the tracking form above.")
        if st.toggle("Edit the template (shared by all labels)", key="edit-pitch"):
            render_pitch_editor(template, backend)


def render_pitch_editor(template: str, backend: DashboardBackend) -> None:
    st.caption(
        "Variables: ${label}, ${example_release}, ${fans}, ${artist}, ${city}, "
        "${latest_release}, ${links}. A first line `Subject: ...` sets the subject. "
        "Save an empty template to restore the default."
    )
    with st.form("pitch-template"):
        text = st.text_area("Template", value=template, height=320)
        if not st.form_submit_button("Save template", type="primary"):
            return
    try:
        backend.save_pitch_template(text)
    except StoreError as exc:
        st.error(f"Not saved: {exc}")
        return
    load_pitch_template.clear()
    st.toast("Template saved")
    st.rerun()


def _link_label(url: str) -> str:
    host = urlparse(url).hostname or url
    return host.removeprefix("www.")


def render_tracking_form(
    selected: LabelScore,
    current: Mapping[str, str],
    backend: DashboardBackend,
    suggested_contact: str = "",
) -> None:
    """Edit and save the selected label's demo contact, policy, status, dates and notes."""
    s = selected.signals
    st.markdown("**Tracking**")
    with st.form(f"tracking-{s.key}", border=True):
        left, right = st.columns(2)
        status = left.selectbox(
            "Status", STATUS_OPTIONS, index=option_index(STATUS_OPTIONS, current.get("status"))
        )
        policy = right.selectbox(
            "Demo policy",
            POLICY_OPTIONS,
            index=option_index(POLICY_OPTIONS, current.get("demo_policy")),
        )
        contact = st.text_input(
            "Demo contact",
            value=current.get("demo_contact") or suggested_contact,
            placeholder="email or link",
            help="Pre-filled from the label's Discogs page when known; check it before sending.",
        )
        sent = left.date_input("Sent", value=parse_iso_date(current.get("sent_date")))
        follow_up = right.date_input(
            "Follow up", value=parse_iso_date(current.get("follow_up_date"))
        )
        notes = st.text_area("Notes", value=current.get("notes", ""))
        if not st.form_submit_button("Save", type="primary"):
            return
    values = {
        "status": status,
        "demo_policy": policy,
        "demo_contact": contact,
        "sent_date": iso_or_empty(sent),
        "follow_up_date": iso_or_empty(follow_up),
        "notes": notes,
    }
    try:
        backend.save_tracking(s.key, s.display_name, values)
    except StoreError as exc:
        st.error(f"Not saved: {exc}")
        return
    refresh_saved_files()
    st.toast(f"Saved tracking for {s.display_name}")
    st.rerun()


# --- links tab -----------------------------------------------------------------------------


def render_links(
    config: Config, data: RankingData | None, backend: DashboardBackend, key: str
) -> None:
    st.caption(
        "Links are saved right away and used by the next update (start one in the Update tab)."
    )
    try:
        inputs = load_inputs(key)
    except (StoreError, InputsError) as exc:
        st.error(f"Could not read the saved links: {exc}")
        return
    fans = data.fans_per_seed if data else {}
    resolved = {label.url: label for label in data.tracked} if data else {}
    seeds_column, labels_column = st.columns(2)
    with seeds_column:
        st.subheader("Seed releases")
        names = " / ".join((config.artist.name, *config.artist.aliases))
        st.markdown(
            "A Bandcamp release whose **supporters** are added to the fan overlap: another "
            f"{names} release, or a release of an artist with a similar sound."
        )
        render_add_form(backend, SEED_RELEASES, "https://artist.bandcamp.com/album/...")
        for seed in config.bandcamp.seed_releases:
            if seed not in {link.url for link in inputs.seed_releases}:
                st.markdown(f"- {seed} · {fans.get(seed, 0)} fans · *from config.yaml*")
        for link in inputs.seed_releases:
            count = fans.get(link.url)
            state = f"{count} fans" if count is not None else "waiting for the next update"
            render_saved_link(backend, SEED_RELEASES, link.url, link.note, state)
    with labels_column:
        st.subheader("Tracked labels")
        st.markdown(
            "A label to **always rank and enrich**, even if no supporter owns it: any page of "
            "its Bandcamp (e.g. `https://label.bandcamp.com`) or its Discogs label page."
        )
        render_add_form(backend, TRACKED_LABELS, "https://label.bandcamp.com")
        for link in inputs.tracked_labels:
            label = resolved.get(link.url)
            if label is None:
                state = "waiting for the next update"
            elif label.status != "ok":
                state = "could not be read (check the link)"
            else:
                state = f"found: {label.discogs_name or label.account}"
            render_saved_link(backend, TRACKED_LABELS, link.url, link.note, state)


def render_add_form(backend: DashboardBackend, kind: str, placeholder: str) -> None:
    """Add a link; an off-style seed waits for an explicit "Add anyway"."""
    pending_key = f"pending-{kind}"
    with st.form(f"add-{kind}", clear_on_submit=True):
        url = st.text_input("Link", placeholder=placeholder)
        note = st.text_input("Note (optional)")
        if st.form_submit_button("Add", type="primary"):
            st.session_state.pop(pending_key, None)
            _save_link(backend, kind, url, note, force=False)
    pending = st.session_state.get(pending_key)
    if pending:
        st.warning(
            f"{pending['message'].capitalize()}. Its supporters would pull the ranking "
            "towards another sound."
        )
        if st.button("Add anyway", key=f"force-{kind}"):
            st.session_state.pop(pending_key, None)
            _save_link(backend, kind, pending["url"], pending["note"], force=True)


def _save_link(backend: DashboardBackend, kind: str, url: str, note: str, *, force: bool) -> None:
    try:
        notice = backend.add_link(kind, url, note, force=force)
    except SeedGenreWarning as exc:
        st.session_state[f"pending-{kind}"] = {"url": url, "note": note, "message": str(exc)}
        return
    except InputsError as exc:
        st.error(str(exc))
        return
    except StoreError as exc:
        st.error(f"Not saved: {exc}")
        return
    refresh_saved_files()
    st.toast(notice or "Link saved: it will be used by the next update")
    st.rerun()


def render_saved_link(
    backend: DashboardBackend, kind: str, url: str, note: str, state: str
) -> None:
    text, remove = st.columns([6, 1], vertical_alignment="center")
    note_text = f" - {note}" if note else ""
    text.markdown(f"- [{url}]({url}){note_text}  \n  *{state}*")
    if remove.button("", icon=":material/delete:", help="Remove", key=f"remove-{kind}-{url}"):
        try:
            backend.remove_link(kind, url)
        except StoreError as exc:
            st.error(f"Not saved: {exc}")
            return
        refresh_saved_files()
        st.rerun()


# --- update tab ----------------------------------------------------------------------------


def render_update(backend: DashboardBackend, data: RankingData | None) -> None:
    updated = data.updated[:16].replace("T", " ") if data and data.updated else "never"
    st.markdown(f"Data last updated: **{updated} UTC**. The update also runs every Monday.")
    if not backend.hosted:
        st.info("Running locally: update with `label-scout run`, then reload this page.")
        return
    render_run_status(backend)


@st.fragment(run_every=RUN_STATUS_TTL)
def render_run_status(backend: DashboardBackend) -> None:
    """Latest update run, refreshed every few seconds, and the button to start one."""
    try:
        run = backend.latest_run()
    except StoreError as exc:
        st.error(str(exc))
        return
    if run is not None:
        outcome = run.conclusion or run.status.replace("_", " ")
        started = run.created_at[:16].replace("T", " ")
        st.markdown(f"Latest update: **{outcome}** (started {started} UTC) · [details]({run.url})")
    running = run is not None and run.active
    st.button(
        "Update now",
        type="primary",
        disabled=running,
        help="Collects Bandcamp and Discogs again with the saved links (10 to 40 minutes).",
        on_click=_start_update,
        args=(backend,),
    )
    if running:
        st.caption("An update is running. Reload the page once it has finished.")


def _start_update(backend: DashboardBackend) -> None:
    try:
        backend.start_update()
    except StoreError as exc:
        st.error(f"Could not start the update: {exc}")
        return
    st.toast("Update started: it takes 10 to 40 minutes")


def _config_path_from_argv(argv: Sequence[str]) -> Path:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--config", default="config.yaml")
    args, _unknown = parser.parse_known_args(argv)
    return Path(args.config)


if __name__ == "__main__":
    main(_config_path_from_argv(sys.argv[1:]))
