"""GitHub REST API: save dashboard files in the repository and start the update workflow.

Needs a fine-grained personal access token limited to the repository, with
"Contents: read and write" and "Actions: read and write" permissions.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any

import requests

from label_scout.stores import ConflictError, StoredFile, StoreError

API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
TIMEOUT_SECONDS = 20
CONFLICT_STATUS = frozenset({409, 422})  # stale sha or concurrent update
ACTIVE_RUN_STATUSES = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})


@dataclass(frozen=True)
class WorkflowRun:
    """Latest run of the update workflow."""

    status: str  # queued | in_progress | completed ...
    conclusion: str | None  # success | failure | cancelled ... once completed
    url: str
    created_at: str

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_RUN_STATUSES


class GitHubClient:
    """Thin authenticated wrapper over the GitHub REST API for one repository."""

    def __init__(
        self, repository: str, token: str, *, session: requests.Session | None = None
    ) -> None:
        self._repository = repository
        self._session = session or requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
            }
        )

    def request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        """Call ``/repos/<repository>/<path>``; network failures become :class:`StoreError`."""
        url = f"{API_URL}/repos/{self._repository}/{path}"
        try:
            return self._session.request(method, url, timeout=TIMEOUT_SECONDS, **kwargs)
        except requests.RequestException as exc:
            raise StoreError(f"GitHub is unreachable: {exc}") from exc


class GitHubFileStore:
    """Files of one branch, read and committed through the contents API."""

    def __init__(self, client: GitHubClient, branch: str) -> None:
        self._client = client
        self._branch = branch

    def read(self, path: str) -> StoredFile:
        """Read ``path`` on the branch; a missing file reads as empty with no version."""
        response = self._client.request("GET", f"contents/{path}", params={"ref": self._branch})
        if response.status_code == 404:
            return StoredFile(None, None)
        _raise_for_status(response, f"reading {path}")
        data = response.json()
        text = base64.b64decode(data["content"]).decode("utf-8")
        return StoredFile(text, data["sha"])

    def write(self, path: str, text: str, version: str | None, message: str) -> None:
        """Commit ``text`` to ``path``; ``version`` is the blob sha read before (None: new)."""
        body = {
            "message": message,
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            "branch": self._branch,
        }
        if version is not None:
            body["sha"] = version
        response = self._client.request("PUT", f"contents/{path}", json=body)
        if response.status_code in CONFLICT_STATUS:
            raise ConflictError(f"{path} changed on GitHub since it was read")
        _raise_for_status(response, f"saving {path}")


class UpdateWorkflow:
    """The repository's data update workflow (start it, read its latest run)."""

    def __init__(self, client: GitHubClient, workflow_file: str, branch: str) -> None:
        self._client = client
        self._path = f"actions/workflows/{workflow_file}"
        self._branch = branch

    def start(self) -> None:
        """Start a run on the branch (``workflow_dispatch``)."""
        response = self._client.request(
            "POST", f"{self._path}/dispatches", json={"ref": self._branch}
        )
        _raise_for_status(response, "starting the update")

    def latest_run(self) -> WorkflowRun | None:
        """The most recent run, or ``None`` if the workflow never ran."""
        response = self._client.request("GET", f"{self._path}/runs", params={"per_page": 1})
        _raise_for_status(response, "reading the update status")
        runs = response.json().get("workflow_runs") or []
        if not runs:
            return None
        run = runs[0]
        return WorkflowRun(
            status=run.get("status", ""),
            conclusion=run.get("conclusion"),
            url=run.get("html_url", ""),
            created_at=run.get("created_at", ""),
        )


def _raise_for_status(response: requests.Response, action: str) -> None:
    if response.ok:
        return
    hint = " (check the token's permissions)" if response.status_code in (401, 403) else ""
    raise StoreError(f"GitHub error while {action}: HTTP {response.status_code}{hint}")
