from __future__ import annotations

import json
from typing import Any

import pytest
import requests

from label_scout import trello_sync
from label_scout.trello_sync import (
    LIST_ORDER,
    NOTES_HEADER,
    SyncItem,
    TrelloClient,
    TrelloError,
    items_from_tracking,
    sync,
)


class FakeTrello(requests.Session):
    """An in-memory board answering the few endpoints the sync uses."""

    def __init__(self, lists: dict[str, str] | None = None) -> None:
        super().__init__()
        self.lists = dict(lists or {})  # name -> id
        self.cards: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        path = url.removeprefix(trello_sync.API_URL + "/")
        params = kwargs["params"]
        assert params["key"] == "k" and params["token"] == "t"
        self.calls.append((method, path))
        if method == "GET" and path.endswith("/lists"):
            body: Any = [{"id": i, "name": n} for n, i in self.lists.items()]
        elif method == "POST" and path == "lists":
            self.lists[params["name"]] = f"list-{len(self.lists)}"
            body = {"id": self.lists[params["name"]]}
        elif method == "GET" and path.endswith("/cards"):
            body = list(self.cards.values())
        elif method == "POST" and path == "cards":
            card_id = f"card-{len(self.cards)}"
            self.cards[card_id] = {
                "id": card_id,
                "name": params["name"],
                "desc": params["desc"],
                "idList": params["idList"],
                "due": params["due"] or None,
            }
            body = self.cards[card_id]
        elif method == "PUT" and path.startswith("cards/"):
            card = self.cards[path.split("/")[1]]
            for field, value in params.items():
                if field not in ("key", "token"):
                    card[field] = value or None
            body = card
        else:
            raise AssertionError(f"unexpected call {method} {path}")
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(body).encode()
        return response


LABELS = {
    "welter": {
        "label": "Welter Records",
        "status": "sent",
        "demo_contact": "demo@welter.ro",
        "follow_up_date": "2026-11-01",
    },
    "pirka": {"label": "Pirka", "status": ""},  # no status: not synced
}
BOOKINGS = {"venue:fabric@london": {"name": "Fabric", "status": "to contact", "contact": "@fabric"}}


def test_items_from_tracking() -> None:
    items = items_from_tracking(LABELS, BOOKINGS)
    assert [(i.name, i.status) for i in items] == [
        ("Fabric", "to contact"),
        ("Welter Records", "sent"),
    ]
    assert "**Kind:** club" in items[0].details


def test_first_sync_creates_lists_and_cards() -> None:
    board = FakeTrello()
    stats = sync(
        TrelloClient("k", "t", session=board), "board", items_from_tracking(LABELS, BOOKINGS)
    )
    assert list(board.lists) == list(LIST_ORDER)
    assert (stats.created, stats.updated) == (2, 0)
    welter = next(c for c in board.cards.values() if c["name"] == "Welter Records")
    assert welter["idList"] == board.lists["Sent"]
    assert welter["due"] == "2026-11-01T09:00:00.000Z"
    assert "label-scout:welter" in welter["desc"]


def test_second_sync_moves_cards_and_keeps_user_notes() -> None:
    board = FakeTrello()
    client = TrelloClient("k", "t", session=board)
    sync(client, "board", items_from_tracking(LABELS, BOOKINGS))
    card = next(c for c in board.cards.values() if c["name"] == "Welter Records")
    card["desc"] += "\nCalled them on Monday."  # written by hand in Trello
    replied = LABELS | {"welter": LABELS["welter"] | {"status": "replied"}}
    stats = sync(client, "board", items_from_tracking(replied, BOOKINGS))
    assert (stats.created, stats.updated, stats.unchanged) == (0, 1, 1)
    assert card["idList"] == board.lists["Replied"]
    assert card["desc"].endswith(NOTES_HEADER + "\nCalled them on Monday.")


def test_errors() -> None:
    class Down(requests.Session):
        def request(self, *args: Any, **kwargs: Any) -> requests.Response:  # type: ignore[override]
            response = requests.Response()
            response.status_code = 401
            return response

    with pytest.raises(TrelloError, match="TRELLO_KEY"):
        sync(TrelloClient("k", "t", session=Down()), "board", [SyncItem("k", "K", "sent", ())])
