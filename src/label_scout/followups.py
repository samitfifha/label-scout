"""What to follow up: labels, promoters and clubs whose follow-up is due. Pure functions.

An item is listed when its follow-up date has passed (or is within the coming days), or when
it was marked ``sent`` more than :data:`NO_REPLY_DAYS` days ago with no follow-up date.
Closed statuses (signed, rejected, booked, declined) are never listed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from label_scout.dates import parse_iso_date
from label_scout.tracking import Row

NO_REPLY_DAYS = 14
UPCOMING_DAYS = 7
CLOSED_STATUSES = frozenset({"signed", "rejected", "booked", "declined"})
SENT = "sent"
KIND_LABEL = "label"


@dataclass(frozen=True)
class FollowUp:
    """One item to follow up."""

    kind: str  # label | promoter | venue
    key: str
    name: str
    status: str
    contact: str
    due: date
    reason: str

    @property
    def overdue(self) -> bool:
        return self.reason != "coming up"


def followups(
    label_tracking: Mapping[str, Row],
    booking_tracking: Mapping[str, Row],
    *,
    today: date,
) -> list[FollowUp]:
    """Due and upcoming follow-ups, oldest first."""
    sources = [
        (KIND_LABEL, key, row.get("label", key), row, "demo_contact")
        for key, row in label_tracking.items()
    ] + [
        (key.split(":", 1)[0], key, row.get("name", key), row, "contact")
        for key, row in booking_tracking.items()
    ]
    items = []
    for kind, key, name, row, contact_column in sources:
        item = _followup(kind, key, name, row, contact_column, today)
        if item is not None:
            items.append(item)
    return sorted(items, key=lambda f: (f.due, f.name.casefold()))


def _followup(
    kind: str, key: str, name: str, row: Row, contact_column: str, today: date
) -> FollowUp | None:
    status = row.get("status", "")
    if status in CLOSED_STATUSES:
        return None
    follow_up = parse_iso_date(row.get("follow_up_date"))
    sent = parse_iso_date(row.get("sent_date"))
    if follow_up is not None:
        if follow_up <= today:
            reason = f"follow-up date passed {(today - follow_up).days} day(s) ago"
        elif follow_up <= today + timedelta(days=UPCOMING_DAYS):
            reason = "coming up"
        else:
            return None
        due = follow_up
    elif status == SENT and sent is not None and (today - sent).days >= NO_REPLY_DAYS:
        reason = f"sent {(today - sent).days} days ago, no reply recorded"
        due = sent + timedelta(days=NO_REPLY_DAYS)
    else:
        return None
    return FollowUp(kind, key, name, status, row.get(contact_column, ""), due, reason)
