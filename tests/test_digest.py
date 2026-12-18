from __future__ import annotations

from datetime import date

from label_scout.digest import build_digest
from label_scout.followups import FollowUp
from label_scout.history import NewRelease, RankChange, WhatsNew


def test_digest_sections() -> None:
    due = [
        FollowUp(
            "label",
            "welter",
            "Welter",
            "sent",
            "demo@welter.ro",
            date(2026, 10, 20),
            "follow-up date passed 5 day(s) ago",
        ),
        FollowUp("promoter", "promoter:x", "X", "replied", "", date(2026, 10, 28), "coming up"),
    ]
    news = WhatsNew(
        since="2026-10-18",
        entered_top=(RankChange("Pirka", "pirka", 3, None),),
        new_releases=(NewRelease("Welter", "Raresh - New", 2026, 42),),
    )
    text = build_digest(
        today=date(2026, 10, 25),
        artist="Gisco",
        due=due,
        news=news,
        scores=[],
        contacts={},
        bookings={},
        dashboard_url="https://example.streamlit.app",
    )
    assert "- [ ] **Welter** - label (demo@welter.ro): follow-up date passed 5 day(s) ago" in text
    assert "*(coming up)*" in text
    assert "**Pirka** entered the top at #3 (new)" in text
    assert "[Raresh - New (2026)](https://www.discogs.com/release/42)" in text
    assert "No events entered yet" in text


def test_quiet_week() -> None:
    text = build_digest(
        today=date(2026, 10, 25),
        artist="Gisco",
        due=[],
        news=WhatsNew(since="2026-10-18"),
        scores=[],
        contacts={},
        bookings={},
    )
    assert "Nothing due this week." in text and "No change in the top labels." in text
