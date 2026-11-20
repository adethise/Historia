"""Chronicles: one campaign's repository of sessions, audio, and transcripts.

A Chronicle is a user-chosen folder::

    <folder>/chronicle.json
    <folder>/sessions/<session_id>/...
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.storage.atomic import write_new_file
from historia.storage.journal import dumps
from historia.storage.vault import MANIFEST, SessionVault

CHRONICLE_FILE = "chronicle.json"
SCHEMA_VERSION = 1


class ChronicleError(Exception):
    pass


def enclosing_git_repo(path: Path) -> Path | None:
    """The nearest folder at or above ``path`` that contains ``.git``, if any."""
    for candidate in [path.resolve(), *path.resolve().parents]:
        if (candidate / ".git").exists():
            return candidate
    return None


@dataclass(frozen=True)
class SessionSummary:
    id: str
    title: str
    state: str
    created_utc: str
    path: Path


@dataclass(frozen=True)
class Chronicle:
    root: Path
    id: str
    name: str
    created_utc: str
    schema_version: int

    @property
    def sessions_dir(self) -> Path:
        return self.root / "sessions"

    @classmethod
    def create(cls, root: Path, name: str, clock: Clock) -> Chronicle:
        name = name.strip()
        if not name:
            raise ChronicleError("a Chronicle needs a name")
        if (root / CHRONICLE_FILE).exists():
            raise ChronicleError(f"{root} already holds a Chronicle")
        if root.exists() and any(root.iterdir()):
            raise ChronicleError(f"{root} is not empty; choose an empty or new folder")
        repo = enclosing_git_repo(root)
        if repo is not None:
            raise ChronicleError(
                f"{root} is inside the git repository {repo}. Recordings must never be "
                "stored in a code repository; choose a folder outside it."
            )
        root.mkdir(parents=True, exist_ok=True)
        (root / "sessions").mkdir()
        meta = {
            "id": new_id(),
            "name": name,
            "created_utc": iso_utc(clock.utc_now()),
            "schema_version": SCHEMA_VERSION,
        }
        write_new_file(root / CHRONICLE_FILE, (dumps(meta) + "\n").encode("utf-8"))
        return cls._from_meta(root, meta)

    @classmethod
    def open(cls, root: Path) -> Chronicle:
        path = root / CHRONICLE_FILE
        if not path.is_file():
            raise ChronicleError(f"{root} is not a Chronicle (no {CHRONICLE_FILE})")
        meta = json.loads(path.read_text(encoding="utf-8"))
        if meta.get("schema_version") != SCHEMA_VERSION:
            raise ChronicleError(f"unsupported Chronicle schema {meta.get('schema_version')}")
        (root / "sessions").mkdir(exist_ok=True)
        return cls._from_meta(root, meta)

    @classmethod
    def _from_meta(cls, root: Path, meta: dict[str, Any]) -> Chronicle:
        return cls(
            root=root,
            id=meta["id"],
            name=meta["name"],
            created_utc=meta["created_utc"],
            schema_version=meta["schema_version"],
        )

    def create_session_vault(self, session_id: str) -> SessionVault:
        return SessionVault.create(self.sessions_dir, session_id)

    def open_session_vault(self, session_id: str) -> SessionVault:
        return SessionVault.open(self.sessions_dir / session_id)

    def list_sessions(self) -> list[SessionSummary]:
        out = []
        for d in sorted(self.sessions_dir.iterdir()):
            if not d.is_dir():
                continue
            try:
                m = json.loads((d / MANIFEST).read_text(encoding="utf-8"))
                out.append(
                    SessionSummary(
                        id=m["id"],
                        title=m.get("title", ""),
                        state=m.get("state", "unknown"),
                        created_utc=m.get("created_utc", ""),
                        path=d,
                    )
                )
            except (OSError, ValueError, KeyError):
                out.append(SessionSummary(d.name, "", "unreadable", "", d))
        out.sort(key=lambda s: s.created_utc)
        return out
