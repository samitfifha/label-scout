"""Dashboard "Bookings" tab: promoters and clubs ranking, events, reference artists (v2)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date

import pandas as pd
import streamlit as st

from label_scout.aggregate import LabelGroups
from label_scout.booking_scores import (
    PROMOTER,
    VENUE,
    BookingScore,
    rank_bookings,
    suggest_artists,
)
from label_scout.bookings import (
    LINEUP_SEPARATOR,
    STATUS_DISMISSED,
    STATUS_REFERENCE,
    BookingsError,
    Event,
    ReferenceArtist,
    import_template,
    reference_keys,
    research_links,
)
from label_scout.config import Config
from label_scout.dashboard_backend import DashboardBackend
from label_scout.dashboard_common import option_index
from label_scout.dates import iso_or_empty, parse_iso_date
from label_scout.models import LabelScore
from label_scout.stores import StoreError
from label_scout.tracking import BOOKING_STATUS_OPTIONS, Row

SAVED_FILES_TTL = 60
KIND_LABELS = {PROMOTER: "Promoters", VENUE: "Clubs"}
REMOVE = ("Remove", ":material/delete:", "removed")
RESTORE = ("Restore", ":material/undo:", "can be suggested again")
COMPONENT_LABELS = {
    "affinity": "Affinity",
    "activity": "Activity",
    "recency": "Recency",
    "region": "Region fit",
}


@st.cache_data(ttl=SAVED_FILES_TTL, show_spinner=False)
def load_events(_backend: DashboardBackend, cache_key: str) -> dict[str, Event]:
    del cache_key  # only part of the cache key
    return _backend.events()


@st.cache_data(ttl=SAVED_FILES_TTL, show_spinner=False)
def load_artists(_backend: DashboardBackend, cache_key: str) -> dict[str, ReferenceArtist]:
    del cache_key
    return _backend.artists()


@st.cache_data(ttl=SAVED_FILES_TTL, show_spinner=False)
def load_booking_tracking(_backend: DashboardBackend, cache_key: str) -> dict[str, Row]:
    del cache_key
    return _backend.booking_tracking()


def clear_caches() -> None:
    """Forget cached bookings files so the next render shows what was just saved."""
    load_events.clear()
    load_artists.clear()
    load_booking_tracking.clear()


def render_bookings(
    config: Config,
    backend: DashboardBackend,
    cache_key: str,
    label_scores: Sequence[LabelScore],
    groups: LabelGroups | None,
) -> None:
    """The whole Bookings tab."""
    try:
        events = load_events(backend, cache_key)
        artists = load_artists(backend, cache_key)
        tracking = load_booking_tracking(backend, cache_key)
    except (StoreError, BookingsError) as exc:
        st.error(f"Could not read the bookings files: {exc}")
        return
    st.caption(
        "Who books artists close to your sound: add the events you see (RA, Instagram...), "
        "confirm your reference artists, and the promoters and clubs get ranked."
    )
    ranking_tab, events_tab, artists_tab = st.tabs(
        ["Promoters & clubs", f"Events ({len(events)})", "Reference artists"]
    )
    with ranking_tab:
        render_ranking(config, events, artists, tracking, backend)
    with events_tab:
        render_events(events, backend)
    with artists_tab:
        render_artists(config, artists, label_scores, groups, backend)


# --- ranking -------------------------------------------------------------------------------


def render_ranking(
    config: Config,
    events: Mapping[str, Event],
    artists: Mapping[str, ReferenceArtist],
    tracking: Mapping[str, Row],
    backend: DashboardBackend,
) -> None:
    references = reference_keys(artists)
    if not events:
        st.info("No events yet: add some in the Events tab.")
        return
    if not references:
        st.warning("No reference artists yet: confirm some in the Reference artists tab.")
    ranking = rank_bookings(events.values(), references, config, today=date.today())
    kind = st.radio("Show", (PROMOTER, VENUE), format_func=KIND_LABELS.__getitem__, horizontal=True)
    scores = ranking[kind]
    cities = sorted({s.entity.city for s in scores if s.entity.city})
    chosen = st.multiselect("City", cities, placeholder="All cities")
    shown = [s for s in scores if not chosen or s.entity.city in chosen]
    if not shown:
        st.info("Nothing matches this city filter.")
        return
    selected = render_entity_table(shown, tracking)
    render_entity_detail(selected, config, tracking.get(selected.entity.key, {}), backend)


def render_entity_table(
    scores: Sequence[BookingScore], tracking: Mapping[str, Row]
) -> BookingScore:
    frame = pd.DataFrame(
        [
            {
                "rank": rank,
                "name": s.entity.name,
                "city": s.entity.city,
                "country": s.entity.country,
                "score": s.score,
                "status": tracking.get(s.entity.key, {}).get("status", ""),
                "reference artists": len(s.entity.reference_artists),
                "who": ", ".join(s.entity.reference_artists),
                "events": len(s.entity.events),
                "last reference event": s.entity.last_reference_date,
            }
            for rank, s in enumerate(scores, start=1)
        ]
    )
    event = st.dataframe(
        frame,
        hide_index=True,
        use_container_width=True,
        on_select="rerun",
        selection_mode="single-row",
        column_config={
            "rank": st.column_config.NumberColumn("#", width="small"),
            "score": st.column_config.ProgressColumn(
                "Score", min_value=0, max_value=100, format="%.1f"
            ),
            "last reference event": st.column_config.DateColumn(),
        },
    )
    rows = event.selection.rows
    return scores[rows[0]] if rows else scores[0]


def render_entity_detail(
    selected: BookingScore, config: Config, current: Mapping[str, str], backend: DashboardBackend
) -> None:
    entity = selected.entity
    st.subheader(f"{entity.name} - {selected.score:.1f}")
    st.caption(" | ".join(filter(None, (entity.city, entity.country, entity.region))))
    for column, (component, label) in zip(
        st.columns(len(COMPONENT_LABELS)), COMPONENT_LABELS.items(), strict=True
    ):
        value = selected.breakdown[component]
        weight = config.bookings.weights[component]
        column.metric(label, f"{value:.2f}", help=f"weight {weight:.0%}")
        column.progress(value)
    st.dataframe(
        events_frame(entity.events),
        hide_index=True,
        use_container_width=True,
        column_config={"link": st.column_config.LinkColumn(display_text="open")},
    )
    render_booking_tracking_form(entity.key, entity.name, current, backend)


def render_booking_tracking_form(
    key: str, name: str, current: Mapping[str, str], backend: DashboardBackend
) -> None:
    st.markdown("**Tracking**")
    with st.form(f"booking-tracking-{key}", border=True):
        left, right = st.columns(2)
        status = left.selectbox(
            "Status",
            BOOKING_STATUS_OPTIONS,
            index=option_index(BOOKING_STATUS_OPTIONS, current.get("status")),
        )
        contact = right.text_input(
            "Contact", value=current.get("contact", ""), placeholder="email, Instagram, link"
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
        "contact": contact,
        "sent_date": iso_or_empty(sent),
        "follow_up_date": iso_or_empty(follow_up),
        "notes": notes,
    }
    try:
        backend.save_booking_tracking(key, name, values)
    except StoreError as exc:
        st.error(f"Not saved: {exc}")
        return
    _saved(f"Saved tracking for {name}")


# --- events --------------------------------------------------------------------------------


def events_frame(events: Sequence[Event]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "date": e.date,
                "city": e.city,
                "venue": e.venue,
                "promoter": e.promoter,
                "lineup": LINEUP_SEPARATOR.join(e.lineup),
                "link": e.url or None,
                "note": e.note,
            }
            for e in events
        ],
        columns=["date", "city", "venue", "promoter", "lineup", "link", "note"],
    )


EVENTS_GUIDE = """
1. In **Reference artists**, open an artist's **RA** link and go to their *Past events*
   (or their Instagram / Bandcamp for upcoming dates).
2. Copy the gigs that matter (Europe / MENA, last two years) into a spreadsheet with the
   columns `date, city, country, venue, promoter, lineup, link` - one row per event, the
   lineup separated by `;`. Ten minutes per artist is enough.
3. Export it as CSV (*File > Download > CSV*) and import it on the right. Re-importing the
   same file never creates duplicates, so you can keep adding rows to one sheet.
"""


def render_events(events: Mapping[str, Event], backend: DashboardBackend) -> None:
    with st.expander(":material/lightbulb: How to fill in events quickly"):
        st.markdown(EVENTS_GUIDE)
    add_column, import_column = st.columns(2)
    with add_column:
        render_add_event(backend)
    with import_column:
        render_import(backend)
    st.subheader("Saved events")
    if not events:
        st.info("No events yet.")
        return
    ordered = sorted(events.values(), key=lambda e: (e.date, e.id), reverse=True)
    selection = st.dataframe(
        events_frame(ordered),
        hide_index=True,
        use_container_width=True,
        on_select="rerun",
        selection_mode="multi-row",
        column_config={"link": st.column_config.LinkColumn(display_text="open")},
    )
    chosen = [ordered[i] for i in selection.selection.rows]
    if chosen and st.button(f"Delete {len(chosen)} selected event(s)", icon=":material/delete:"):
        try:
            for event in chosen:
                backend.remove_event(event.id)
        except StoreError as exc:
            st.error(f"Not saved: {exc}")
            return
        _saved(f"Deleted {len(chosen)} event(s)")


def render_add_event(backend: DashboardBackend) -> None:
    st.subheader("Add an event")
    with st.form("add-event", clear_on_submit=True):
        day = st.date_input("Date", value=None)
        left, right = st.columns(2)
        city = left.text_input("City")
        country = right.text_input("Country", placeholder="e.g. Romania, UK, Tunisia")
        venue = left.text_input("Club / venue")
        promoter = right.text_input("Promoter / collective")
        lineup = st.text_area("Lineup", placeholder="One artist per line, or separated by ;")
        url = st.text_input("Link (RA, Instagram...)", placeholder="https://")
        note = st.text_input("Note (optional)")
        if not st.form_submit_button("Add event", type="primary"):
            return
    fields = {
        "date": iso_or_empty(day),
        "city": city,
        "country": country,
        "venue": venue,
        "promoter": promoter,
        "lineup": lineup,
        "url": url,
        "note": note,
    }
    try:
        added = backend.add_event(fields)
    except BookingsError as exc:
        st.error(str(exc))
        return
    except StoreError as exc:
        st.error(f"Not saved: {exc}")
        return
    _saved("Event added" if added else "This event was already saved")


def render_import(backend: DashboardBackend) -> None:
    st.subheader("Import a CSV file")
    st.markdown(
        "From a spreadsheet: *File > Download > CSV*. Columns: date, city, country, venue "
        "(or club), promoter (or organiser), lineup (or artists), link, note."
    )
    st.download_button("Download a template", import_template(), "events_template.csv", "text/csv")
    uploaded = st.file_uploader("CSV file", type=["csv"])
    if uploaded is None or not st.button("Import", type="primary"):
        return
    try:
        added, duplicates, errors = backend.import_events(uploaded.getvalue().decode("utf-8-sig"))
    except (BookingsError, UnicodeDecodeError) as exc:
        st.error(f"Not imported: {exc}")
        return
    except StoreError as exc:
        st.error(f"Not saved: {exc}")
        return
    for error in errors:
        st.warning(f"Skipped {error}")
    clear_caches()
    st.success(f"{added} event(s) imported, {duplicates} already saved, {len(errors)} skipped.")


# --- reference artists ---------------------------------------------------------------------


def render_artists(
    config: Config,
    artists: Mapping[str, ReferenceArtist],
    label_scores: Sequence[LabelScore],
    groups: LabelGroups | None,
    backend: DashboardBackend,
) -> None:
    confirmed = sorted(
        (a for a in artists.values() if a.status == STATUS_REFERENCE),
        key=lambda a: a.name.casefold(),
    )
    dismissed = [a for a in artists.values() if a.status == STATUS_DISMISSED]
    mine, suggested = st.columns(2)
    with mine:
        st.subheader(f"Your references ({len(confirmed)})")
        st.markdown("Artists at a level and sound close to yours: events booking them count.")
        with st.form("add-artist", clear_on_submit=True):
            name = st.text_input("Artist name")
            if st.form_submit_button("Add", type="primary"):
                _set_artist(backend, name, STATUS_REFERENCE)
        for artist in confirmed:
            _artist_row(artist, REMOVE, lambda a=artist: backend.remove_artist(a.key))
    with suggested:
        st.subheader("Suggestions")
        if groups is None:
            st.info("Suggestions appear once the label data exists.")
            return
        st.markdown(
            f"Artists releasing on your top {config.bookings.suggestion_labels} labels, "
            "most labels first."
        )
        for suggestion in suggest_artists(label_scores, groups, config, known=set(artists)):
            text, add, dismiss = st.columns([5, 1, 1], vertical_alignment="center")
            labels = ", ".join(suggestion.labels[:3])
            text.markdown(
                f"**{suggestion.name}** · {_links_markdown(suggestion.name)}  \n"
                f"{labels} · {suggestion.releases} releases"
            )
            if add.button("", icon=":material/add:", help="Add", key=f"add-{suggestion.name}"):
                _set_artist(backend, suggestion.name, STATUS_REFERENCE)
            if dismiss.button(
                "", icon=":material/close:", help="Dismiss", key=f"dismiss-{suggestion.name}"
            ):
                _set_artist(backend, suggestion.name, STATUS_DISMISSED)
        if dismissed:
            with st.expander(f"Dismissed ({len(dismissed)})"):
                for artist in dismissed:
                    _artist_row(artist, RESTORE, lambda a=artist: backend.remove_artist(a.key))


def _artist_row(
    artist: ReferenceArtist, action: tuple[str, str, str], callback: Callable[[], None]
) -> None:
    """One artist line with an action button; ``action`` is (label, icon, done message)."""
    label, icon, done = action
    text, button = st.columns([6, 1], vertical_alignment="center")
    note = f" - {artist.note}" if artist.note else ""
    text.markdown(f"- {artist.name}{note} · {_links_markdown(artist.name)}")
    if button.button("", icon=icon, help=label, key=f"{label}-{artist.key}"):
        try:
            callback()
        except StoreError as exc:
            st.error(f"Not saved: {exc}")
            return
        _saved(f"{artist.name}: {done}")


def _set_artist(backend: DashboardBackend, name: str, status: str) -> None:
    try:
        backend.set_artist(name, status)
    except BookingsError as exc:
        st.error(str(exc))
        return
    except StoreError as exc:
        st.error(f"Not saved: {exc}")
        return
    _saved(f"{name}: {'added' if status == STATUS_REFERENCE else 'dismissed'}")


def _links_markdown(name: str) -> str:
    return " · ".join(f"[{site}]({url})" for site, url in research_links(name).items())


def _saved(message: str) -> None:
    clear_caches()
    st.toast(message)
    st.rerun()
