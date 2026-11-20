"""Session evidence vault: one directory per session inside a Chronicle.

Layout (docs/architecture.md, ADR 0006)::

    <session_id>/manifest.json            snapshot, atomically replaced
    <session_id>/audit.jsonl              append-only state/consent/fault journal
    <session_id>/audio/<participant>/<track>/track.json
    <session_id>/audio/<participant>/<track>/chunks.jsonl   append-only chunk index
    <session_id>/audio/<participant>/<track>/000001.ogg ...

Audio chunk files are created exclusively and never overwritten.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from historia.core.models import ChunkRecord
from historia.storage.atomic import PartialChunk, replace_file, sha256_file
from historia.storage.journal import JournalRead, append_jsonl, dumps, read_jsonl

MANIFEST = "manifest.json"
AUDIT = "audit.jsonl"
TRACK_META = "track.json"
CHUNK_INDEX = "chunks.jsonl"
CHUNK_SUFFIX = ".ogg"


def chunk_name(seq: int) -> str:
    return f"{seq:06d}{CHUNK_SUFFIX}"


class SessionVault:
    def __init__(self, root: Path):
        self.root = root

    @property
    def id(self) -> str:
        return self.root.name

    # -- lifecycle -----------------------------------------------------------------

    @classmethod
    def create(cls, sessions_dir: Path, session_id: str) -> SessionVault:
        root = sessions_dir / session_id
        root.mkdir(parents=False, exist_ok=False)
        (root / "audio").mkdir()
        return cls(root)

    @classmethod
    def open(cls, root: Path) -> SessionVault:
        if not (root / MANIFEST).exists() and not (root / AUDIT).exists():
            raise FileNotFoundError(f"not a session directory: {root}")
        return cls(root)

    # -- journals and snapshots ------------------------------------------------------

    def audit(self, record: dict[str, Any]) -> None:
        append_jsonl(self.root / AUDIT, record)

    def read_audit(self) -> JournalRead:
        return read_jsonl(self.root / AUDIT)

    def write_manifest(self, manifest: dict[str, Any]) -> None:
        replace_file(self.root / MANIFEST, (dumps(manifest) + "\n").encode("utf-8"))

    def read_manifest(self) -> dict[str, Any]:
        return json.loads((self.root / MANIFEST).read_text(encoding="utf-8"))

    # -- tracks and chunks -------------------------------------------------------------

    def track_dir(self, participant_id: str, track_id: str) -> Path:
        return self.root / "audio" / participant_id / track_id

    def create_track(self, participant_id: str, track_id: str, meta: dict[str, Any]) -> Path:
        d = self.track_dir(participant_id, track_id)
        d.mkdir(parents=True, exist_ok=False)
        self.write_track_meta(participant_id, track_id, meta)
        return d

    def write_track_meta(self, participant_id: str, track_id: str, meta: dict[str, Any]) -> None:
        path = self.track_dir(participant_id, track_id) / TRACK_META
        replace_file(path, (dumps(meta) + "\n").encode("utf-8"))

    def open_chunk(self, participant_id: str, track_id: str, seq: int) -> PartialChunk:
        return PartialChunk(self.track_dir(participant_id, track_id) / chunk_name(seq))

    def relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def record_chunk(self, participant_id: str, track_id: str, record: ChunkRecord) -> None:
        append_jsonl(self.track_dir(participant_id, track_id) / CHUNK_INDEX, record.to_dict())

    def read_chunks(self, participant_id: str, track_id: str) -> JournalRead:
        return read_jsonl(self.track_dir(participant_id, track_id) / CHUNK_INDEX)

    def track_dirs(self) -> list[tuple[str, str, Path]]:
        """Every ``(participant_id, track_id, path)`` on disk, journal or not."""
        audio = self.root / "audio"
        found = []
        for p in sorted(audio.iterdir()) if audio.exists() else []:
            if p.is_dir():
                found.extend((p.name, t.name, t) for t in sorted(p.iterdir()) if t.is_dir())
        return found

    def verify_chunk(self, record: dict[str, Any]) -> bool:
        """True when the chunk file exists with the recorded length and checksum."""
        path = self.root / record["path"]
        if not path.is_file() or path.stat().st_size != record["byte_length"]:
            return False
        return sha256_file(path) == record["sha256"]

    def unindexed_chunk_files(self) -> list[Path]:
        """Committed chunk files that no chunks.jsonl references (crash after rename)."""
        orphans = []
        for pid, tid, d in self.track_dirs():
            indexed = {r["path"] for r in self.read_chunks(pid, tid).records}
            orphans.extend(
                f for f in sorted(d.glob(f"*{CHUNK_SUFFIX}")) if self.relative(f) not in indexed
            )
        return orphans

    def partial_chunk_files(self) -> list[Path]:
        return sorted(self.root.glob(f"audio/*/*/*{CHUNK_SUFFIX}.partial"))
