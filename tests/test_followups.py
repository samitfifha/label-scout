from __future__ import annotations

import doctest
from datetime import date

from label_scout import dates
from label_scout.followups import followups

TODAY = date(2026, 10, 25)


def test_followups() -> None:
    labels = {
        "welter": {
            "label": "Welter",
            "status": "sent",
            "follow_up_date": "2026-10-20",
            "demo_contact": "demo@welter.ro",
        },
        "pirka": {"label": "Pirka", "status": "sent", "sent_date": "2026-10-01"},
        "fresh": {"label": "Fresh", "status": "sent", "sent_date": "2026-10-20"},
        "soon": {"label": "Soon", "status": "replied", "follow_up_date": "2026-10-30"},
        "later": {"label": "Later", "status": "sent", "follow_up_date": "2026-12-01"},
        "signed": {"label": "Signed", "status": "signed", "follow_up_date": "2026-10-01"},
    }
    bookings = {
        "promoter:sunwaves": {
            "name": "Sunwaves",
            "status": "sent",
            "follow_up_date": "2026-10-25",
            "contact": "@sunwaves",
        },
        "venue:fabric@london": {"name": "Fabric", "status": "declined", "sent_date": "2026-01-01"},
    }
    items = followups(labels, bookings, today=TODAY)
    assert [(f.name, f.kind, f.overdue) for f in items] == [
        ("Pirka", "label", True),
        ("Welter", "label", True),
        ("Sunwaves", "promoter", True),
        ("Soon", "label", False),
    ]
    assert items[1].contact == "demo@welter.ro"
    assert items[0].reason == "sent 24 days ago, no reply recorded"
    assert items[2].reason == "follow-up date passed 0 day(s) ago"


def test_dates_doctests() -> None:
    result = doctest.testmod(dates)
    assert result.attempted > 0 and result.failed == 0
