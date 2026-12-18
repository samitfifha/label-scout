"""Where the dashboard saves what users add: local files, or the GitHub repository.

Streamlit Community Cloud wipes the app's disk on every restart, so the hosted dashboard
saves through the GitHub API (``github_api.GitHubFileStore``) and the weekly update reads the
committed files. Locally, :class:`LocalFileStore` writes next to ``config.yaml``.

Writes are optimistic: each read returns a version, and a write with an outdated version
raises :class:`ConflictError`; :func:`update_file` then re-reads and re-applies the change,
so two people saving at the same time never overwrite each other.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

DEFAULT_ATTEMPTS = 3


class StoreError(RuntimeError):
    """Raised when a file cannot be read or written."""


class ConflictError(StoreError):
    """Raised when the file changed since it was read."""


@dataclass(frozen=True)
class StoredFile:
    """File content (``None`` when it does not exist yet) and its version token."""

    text: str | None
    version: str | None


class FileStore(Protocol):
    """Read and write small text files by repository-relative path."""

    def read(self, path: str) -> StoredFile: ...

    def write(self, path: str, text: str, version: str | None, message: str) -> None: ...


class LocalFileStore:
    """Files under a local folder; the version is the content's SHA-256."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def read(self, path: str) -> StoredFile:
        """Read ``path``; a missing file reads as empty with no version."""
        target = self._root / path
        if not target.is_file():
            return StoredFile(None, None)
        text = target.read_text(encoding="utf-8")
        return StoredFile(text, _digest(text))

    def write(self, path: str, text: str, version: str | None, message: str) -> None:
        """Write ``path`` if it still has ``version`` (``message`` is unused locally)."""
        del message
        if self.read(path).version != version:
            raise ConflictError(f"{path} changed since it was read")
        target = self._root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def update_file(
    store: FileStore,
    path: str,
    change: Callable[[str | None], str],
    message: str,
    attempts: int = DEFAULT_ATTEMPTS,
) -> str:
    """Apply ``change`` to the current content and save it, retrying on conflicts.

    ``change`` receives the latest text (``None`` if the file does not exist) and returns the
    new text; it may raise to abort. Returns the text that was saved.
    """
    for attempt in range(1, attempts + 1):
        current = store.read(path)
        new_text = change(current.text)
        if new_text == current.text:
            return new_text
        try:
            store.write(path, new_text, current.version, message)
        except ConflictError:
            if attempt == attempts:
                raise
            continue
        return new_text
    raise AssertionError("unreachable")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
