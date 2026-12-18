"""One-way sync of tracked labels, promoters and clubs to a Trello board.

Every item with a tracking status gets a card in the list named after its status; the card's
due date is the follow-up date, so Trello reminds you. Cards are found again through a
``label-scout:<key>`` marker line in their description. The sync creates and moves cards and
refreshes the text above the marker it wrote, but never deletes a card or touches what is
written below the marker, so notes and comments added in Trello are kept.

Needs ``TRELLO_KEY`` and ``TRELLO_TOKEN`` (environment) and ``trello.board_id`` (config).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import requests

logger = logging.getLogger(__name__)

API_URL = "https://api.trello.com/1"
TIMEOUT_SECONDS = 20
MARKER_PREFIX = "label-scout:"
NOTES_HEADER = "--- your notes below this line are kept ---"
STATUS_LISTS: Mapping[str, str] = {
    "to contact": "To contact",
    "sent": "Sent",
    "replied": "Replied",
    "signed": "Signed / booked",
    "booked": "Signed / booked",
    "rejected": "Rejected / declined",
    "declined": "Rejected / declined",
}
LIST_ORDER: tuple[str, ...] = (
    "To contact",
    "Sent",
    "Replied",
    "Signed / booked",
    "Rejected / declined",
)


class TrelloError(RuntimeError):
    """Raised when the Trello API cannot be reached or refuses a call."""


@dataclass(frozen=True)
class SyncItem:
    """A tracked label, promoter or club to show on the board."""

    key: str
    name: str
    status: str
    details: tuple[str, ...]  # lines shown in the card description
    due: str = ""  # ISO date of the follow-up


@dataclass(frozen=True)
class Card:
    id: str
    name: str
    desc: str
    list_id: str
    due: str | None


@dataclass(frozen=True)
class SyncStats:
    created: int
    updated: int
    unchanged: int


def items_from_tracking(
    label_tracking: Mapping[str, Mapping[str, str]],
    booking_tracking: Mapping[str, Mapping[str, str]],
) -> list[SyncItem]:
    """Items with a status that maps to a list."""
    items = []
    for key, row in label_tracking.items():
        if row.get("status") in STATUS_LISTS:
            details = _details(
                ("Kind", "label"),
                ("Demo contact", row.get("demo_contact")),
                ("Demo policy", row.get("demo_policy")),
                ("Sent", row.get("sent_date")),
                ("Follow up", row.get("follow_up_date")),
                ("Notes", row.get("notes")),
            )
            items.append(
                SyncItem(
                    key,
                    row.get("label") or key,
                    row["status"],
                    details,
                    row.get("follow_up_date", ""),
                )
            )
    for key, row in booking_tracking.items():
        if row.get("status") in STATUS_LISTS:
            kind = "club" if key.startswith("venue:") else "promoter"
            details = _details(
                ("Kind", kind),
                ("Contact", row.get("contact")),
                ("Sent", row.get("sent_date")),
                ("Follow up", row.get("follow_up_date")),
                ("Notes", row.get("notes")),
            )
            items.append(
                SyncItem(
                    key,
                    row.get("name") or key,
                    row["status"],
                    details,
                    row.get("follow_up_date", ""),
                )
            )
    return sorted(items, key=lambda item: item.name.casefold())


def card_description(item: SyncItem) -> str:
    """The part of the description the sync owns, ending with the marker line."""
    return "\n".join((*item.details, "", f"{MARKER_PREFIX}{item.key}", NOTES_HEADER))


def merged_description(item: SyncItem, existing: str) -> str:
    """New synced text, keeping whatever the user wrote below the notes header."""
    _, header, user_notes = existing.partition(NOTES_HEADER)
    return card_description(item) + (user_notes if header else "")


def marker_of(desc: str) -> str | None:
    """The item key written in a card description, if any."""
    for line in desc.splitlines():
        if line.startswith(MARKER_PREFIX):
            return line[len(MARKER_PREFIX) :].strip() or None
    return None


def due_value(iso_date: str) -> str | None:
    """Trello due timestamp (09:00 UTC) for an ISO date, or ``None``."""
    return f"{iso_date}T09:00:00.000Z" if iso_date else None


class TrelloClient:
    """Minimal Trello REST client."""

    def __init__(self, key: str, token: str, *, session: requests.Session | None = None) -> None:
        self._auth = {"key": key, "token": token}
        self._session = session or requests.Session()

    def _call(self, method: str, path: str, **params: Any) -> Any:
        try:
            response = self._session.request(
                method,
                f"{API_URL}/{path}",
                params={**self._auth, **params},
                timeout=TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise TrelloError(f"Trello is unreachable: {exc}") from exc
        if not response.ok:
            hint = " (check TRELLO_KEY / TRELLO_TOKEN)" if response.status_code == 401 else ""
            raise TrelloError(f"Trello {method} {path}: HTTP {response.status_code}{hint}")
        return response.json()

    def lists(self, board_id: str) -> dict[str, str]:
        return {
            item["name"]: item["id"]
            for item in self._call("GET", f"boards/{board_id}/lists", fields="name")
        }

    def create_list(self, board_id: str, name: str) -> str:
        return self._call("POST", "lists", name=name, idBoard=board_id, pos="bottom")["id"]

    def cards(self, board_id: str) -> list[Card]:
        raw = self._call("GET", f"boards/{board_id}/cards", fields="name,desc,idList,due")
        return [
            Card(c["id"], c.get("name", ""), c.get("desc", ""), c["idList"], c.get("due"))
            for c in raw
        ]

    def create_card(self, list_id: str, name: str, desc: str, due: str | None) -> None:
        self._call("POST", "cards", idList=list_id, name=name, desc=desc, due=due or "")

    def update_card(self, card_id: str, **fields: str | None) -> None:
        self._call("PUT", f"cards/{card_id}", **{k: v or "" for k, v in fields.items()})


def sync(client: TrelloClient, board_id: str, items: Sequence[SyncItem]) -> SyncStats:
    """Create the status lists if needed, then create or update one card per item."""
    lists = client.lists(board_id)
    for name in LIST_ORDER:
        if name not in lists:
            lists[name] = client.create_list(board_id, name)
    cards = {key: card for card in client.cards(board_id) if (key := marker_of(card.desc))}
    created = updated = unchanged = 0
    for item in items:
        list_id = lists[STATUS_LISTS[item.status]]
        due = due_value(item.due)
        card = cards.get(item.key)
        if card is None:
            client.create_card(list_id, item.name, card_description(item), due)
            created += 1
            continue
        desc = merged_description(item, card.desc)
        changes = _changes(card, item.name, desc, list_id, due)
        if changes:
            client.update_card(card.id, **changes)
            updated += 1
        else:
            unchanged += 1
    return SyncStats(created, updated, unchanged)


def _changes(
    card: Card, name: str, desc: str, list_id: str, due: str | None
) -> dict[str, str | None]:
    changes: dict[str, str | None] = {}
    if card.name != name:
        changes["name"] = name
    if card.desc != desc:
        changes["desc"] = desc
    if card.list_id != list_id:
        changes["idList"] = list_id
    if (card.due or "")[:10] != (due or "")[:10]:
        changes["due"] = due
    return changes


def _details(*pairs: tuple[str, str | None]) -> tuple[str, ...]:
    return tuple(f"**{label}:** {value}" for label, value in pairs if value)


def count_by_list(items: Iterable[SyncItem]) -> dict[str, int]:
    """How many items go to each list (for the summary line)."""
    counts: dict[str, int] = {}
    for item in items:
        counts[STATUS_LISTS[item.status]] = counts.get(STATUS_LISTS[item.status], 0) + 1
    return counts
