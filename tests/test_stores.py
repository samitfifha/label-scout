from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
import requests

from label_scout.github_api import GitHubClient, GitHubFileStore, UpdateWorkflow
from label_scout.stores import ConflictError, LocalFileStore, StoredFile, StoreError, update_file

# --- local store ---------------------------------------------------------------------------


def test_local_store_round_trip_and_conflicts(tmp_path: Path) -> None:
    store = LocalFileStore(tmp_path)
    assert store.read("data/x.csv") == StoredFile(None, None)
    store.write("data/x.csv", "one", None, "create")
    first = store.read("data/x.csv")
    assert first.text == "one"
    store.write("data/x.csv", "two", first.version, "update")
    with pytest.raises(ConflictError):
        store.write("data/x.csv", "three", first.version, "stale")
    with pytest.raises(ConflictError):
        store.write("data/x.csv", "three", None, "recreate over existing")


class FlakyStore(LocalFileStore):
    """Simulates someone else saving between our read and our write, ``conflicts`` times."""

    def __init__(self, root: Path, conflicts: int) -> None:
        super().__init__(root)
        self.conflicts = conflicts

    def write(self, path: str, text: str, version: str | None, message: str) -> None:
        if self.conflicts:
            self.conflicts -= 1
            other = (self.read(path).text or "") + "+other"
            super().write(path, other, version, "someone else")
        super().write(path, text, version, message)


def test_update_file_reapplies_the_change_after_a_conflict(tmp_path: Path) -> None:
    store = FlakyStore(tmp_path, conflicts=1)
    saved = update_file(store, "f.txt", lambda text: (text or "") + "+mine", "msg")
    assert saved == "+other+mine"
    assert store.read("f.txt").text == "+other+mine"


def test_update_file_gives_up_after_repeated_conflicts(tmp_path: Path) -> None:
    store = FlakyStore(tmp_path, conflicts=5)
    with pytest.raises(ConflictError):
        update_file(store, "f.txt", lambda text: (text or "") + "x", "msg", attempts=2)


def test_update_file_does_not_write_unchanged_content(tmp_path: Path) -> None:
    store = FlakyStore(tmp_path, conflicts=0)
    store.write("f.txt", "same", None, "create")
    writes: list[str] = []
    store.write = lambda *args: writes.append(args[1])  # type: ignore[method-assign]
    assert update_file(store, "f.txt", lambda text: text or "", "msg") == "same"
    assert writes == []


# --- GitHub --------------------------------------------------------------------------------


def response(status: int, body: Any = None) -> requests.Response:
    raw = requests.Response()
    raw.status_code = status
    raw._content = b"" if body is None else json.dumps(body).encode()
    return raw


class FakeSession(requests.Session):
    def __init__(self, responses: list[requests.Response | Exception]) -> None:
        super().__init__()
        self.responses = responses
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        self.calls.append((method, url, kwargs))
        outcome = self.responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def github(responses: list[requests.Response | Exception]) -> tuple[GitHubClient, FakeSession]:
    session = FakeSession(responses)
    return GitHubClient("me/repo", "secret", session=session), session


def test_github_read_decodes_content_and_sends_auth() -> None:
    content = base64.b64encode("héllo".encode()).decode()
    client, session = github([response(200, {"content": content, "sha": "abc"})])
    assert GitHubFileStore(client, "main").read("inputs.yaml") == StoredFile("héllo", "abc")
    method, url, kwargs = session.calls[0]
    assert (method, url) == ("GET", "https://api.github.com/repos/me/repo/contents/inputs.yaml")
    assert kwargs["params"] == {"ref": "main"}
    assert session.headers["Authorization"] == "Bearer secret"


def test_github_read_missing_file() -> None:
    client, _ = github([response(404)])
    assert GitHubFileStore(client, "main").read("x") == StoredFile(None, None)


def test_github_write_sends_sha_and_branch() -> None:
    client, session = github([response(200, {})])
    GitHubFileStore(client, "main").write("data/t.csv", "body", "abc", "Save tracking")
    body = session.calls[0][2]["json"]
    assert body["sha"] == "abc" and body["branch"] == "main"
    assert base64.b64decode(body["content"]).decode() == "body"


@pytest.mark.parametrize("status", [409, 422])
def test_github_write_conflict(status: int) -> None:
    client, _ = github([response(status)])
    with pytest.raises(ConflictError):
        GitHubFileStore(client, "main").write("x", "y", "old", "m")


@pytest.mark.parametrize(
    ("outcome", "message"),
    [(response(403), "permissions"), (requests.ConnectionError("down"), "unreachable")],
)
def test_github_errors_become_store_errors(
    outcome: requests.Response | Exception, message: str
) -> None:
    client, _ = github([outcome])
    with pytest.raises(StoreError, match=message):
        GitHubFileStore(client, "main").read("x")


def test_workflow_start_and_latest_run() -> None:
    run = {"status": "in_progress", "conclusion": None, "html_url": "u", "created_at": "t"}
    client, session = github([response(204), response(200, {"workflow_runs": [run]})])
    workflow = UpdateWorkflow(client, "update-data.yml", "main")
    workflow.start()
    latest = workflow.latest_run()
    assert latest is not None and latest.active and latest.url == "u"
    assert session.calls[0][1].endswith("/actions/workflows/update-data.yml/dispatches")
    assert session.calls[0][2]["json"] == {"ref": "main"}


def test_workflow_never_ran() -> None:
    client, _ = github([response(200, {"workflow_runs": []})])
    assert UpdateWorkflow(client, "update-data.yml", "main").latest_run() is None
