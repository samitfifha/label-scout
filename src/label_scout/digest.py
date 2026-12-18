"""The weekly digest (Markdown): follow-ups, what's new, current top. Pure functions.

The update workflow posts it as a GitHub issue every week, so GitHub emails it to the
repository's owner; the dashboard's "This week" tab shows the same information.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date

from label_scout.booking_scores import PROMOTER, VENUE, BookingScore
from label_scout.followups import FollowUp
from label_scout.history import WhatsNew
from label_scout.models import LabelScore

TOP_LABELS = 10
TOP_BOOKINGS = 5
KIND_NAMES = {"label": "label", PROMOTER: "promoter", VENUE: "club"}


def build_digest(
    *,
    today: date,
    artist: str,
    due: Sequence[FollowUp],
    news: WhatsNew,
    scores: Sequence[LabelScore],
    contacts: Mapping[str, str],
    bookings: Mapping[str, Sequence[BookingScore]],
    dashboard_url: str = "",
    notify: Sequence[str] = (),
) -> str:
    """The digest as Markdown; ``notify`` accounts are mentioned so GitHub emails them."""
    lines = [f"Weekly update for **{artist}**, {today.isoformat()}."]
    if dashboard_url:
        lines.append(f"Open the dashboard: {dashboard_url}")
    if notify:
        lines.append("cc " + " ".join(f"@{name}" for name in notify))
    lines += ["", *_followups_section(due), "", *_news_section(news), ""]
    lines += [*_top_labels_section(scores, contacts), "", *_bookings_section(bookings)]
    return "\n".join(lines).rstrip() + "\n"


def _followups_section(due: Sequence[FollowUp]) -> list[str]:
    lines = ["## To follow up"]
    if not due:
        return [*lines, "Nothing due this week."]
    for item in due:
        contact = f" ({item.contact})" if item.contact else ""
        marker = "" if item.overdue else " *(coming up)*"
        kind = KIND_NAMES.get(item.kind, item.kind)
        lines.append(f"- [ ] **{item.name}** - {kind}{contact}: {item.reason}{marker}")
    return lines


def _news_section(news: WhatsNew) -> list[str]:
    lines = ["## What's new"]
    if news.since is None:
        return [*lines, "First update recorded: changes will show from next week."]
    lines.append(f"Since {news.since}:")
    if not news.entered_top and not news.new_releases:
        return [*lines, "No change in the top labels."]
    for change in news.entered_top:
        before = f"was #{change.previous_rank}" if change.previous_rank else "new"
        lines.append(f"- **{change.name}** entered the top at #{change.rank} ({before})")
    for release in news.new_releases[:15]:
        year = f" ({release.year})" if release.year else ""
        url = f"https://www.discogs.com/release/{release.release_id}"
        lines.append(f"- New on **{release.label}**: [{release.title}{year}]({url})")
    return lines


def _top_labels_section(scores: Sequence[LabelScore], contacts: Mapping[str, str]) -> list[str]:
    lines = ["## Top labels", "| # | Label | Score | Fans | Contact |", "|---|---|---|---|---|"]
    for rank, entry in enumerate(scores[:TOP_LABELS], start=1):
        s = entry.signals
        contact = contacts.get(s.key, "")
        lines.append(
            f"| {rank} | {s.display_name} | {entry.score:.1f} | {s.fan_overlap} | {contact} |"
        )
    return lines


def _bookings_section(bookings: Mapping[str, Sequence[BookingScore]]) -> list[str]:
    lines = ["## Top promoters and clubs"]
    if not any(bookings.values()):
        return [*lines, "No events entered yet (Bookings tab)."]
    for kind, title in ((PROMOTER, "Promoters"), (VENUE, "Clubs")):
        entries = bookings.get(kind, [])[:TOP_BOOKINGS]
        if entries:
            names = ", ".join(f"{e.entity.name} ({e.entity.city or '?'})" for e in entries)
            lines.append(f"- **{title}:** {names}")
    return lines
