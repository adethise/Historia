"""The frozen review base (ADR 0009).

On a session's first correction, the line projection of its current STT run is
copied once into ``corrections/lines-<base_id>.jsonl`` and described by
``corrections/base.json``. Both are created exclusively and never rewritten, so a
later re-export (new split rule) or a new STT run cannot move a correction.

Layout::

    corrections/base.json               id, run, line rule, line count, sha256 of lines
    corrections/lines-<base_id>.jsonl   the frozen lines
    corrections/corrections.jsonl       correction events (journal.py)
    corrections/.lock                   one reviewing process per session

``lines-<base_id>.jsonl`` is written before ``base.json``. A crash between the two
leaves an orphaned lines file that nothing refers to; it is reported, never reused
or deleted.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.storage.atomic import write_new_file
from historia.storage.journal import dumps
from historia.storage.vault import SessionVault
from historia.transcription import export

CORRECTIONS_DIR = "corrections"
BASE_FILE = "base.json"
SCHEMA_VERSION = 1


class BaseError(Exception):
    """The review base is missing pieces or does not match its recorded hash."""


@dataclass(frozen=True)
class ReviewBase:
    id: str
    session_id: str
    stt_run_id: str
    created_utc: str
    created_by: str
    line_rule: dict[str, Any]
    lines_file: str
    lines_sha256: str
    lines: list[dict[str, Any]] = field(repr=False)

    def to_meta(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "id": self.id,
            "session_id": self.session_id,
            "stt_run_id": self.stt_run_id,
            "created_utc": self.created_utc,
            "created_by": self.created_by,
            "line_rule": self.line_rule,
            "lines_file": self.lines_file,
            "line_count": len(self.lines),
            "lines_sha256": self.lines_sha256,
        }


def corrections_dir(vault: SessionVault) -> Path:
    return vault.root / CORRECTIONS_DIR


def line_rule() -> dict[str, Any]:
    """The deterministic projection that produced the lines (ADR 0012)."""
    return {
        "export_schema": export.SCHEMA_VERSION,
        "rule": export.LINE_RULE,
        "pause_ns": export.PAUSE_NS,
        "max_line_ns": export.MAX_LINE_NS,
        "max_word_ns": export.MAX_WORD_NS,
    }


def _lines_bytes(lines: list[dict[str, Any]]) -> bytes:
    return "".join(dumps(x) + "\n" for x in lines).encode("utf-8")


def load_base(vault: SessionVault) -> ReviewBase | None:
    """The session's review base, or None if review has not started.

    Raises ``BaseError`` if the base is incomplete or its lines changed.
    """
    meta_path = corrections_dir(vault) / BASE_FILE
    if not meta_path.exists():
        return None
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("schema_version") != SCHEMA_VERSION:
        raise BaseError(f"unsupported review base schema {meta.get('schema_version')}")
    lines_path = corrections_dir(vault) / meta["lines_file"]
    if not lines_path.is_file():
        raise BaseError(f"review base lines are missing: {meta['lines_file']}")
    data = lines_path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != meta["lines_sha256"]:
        raise BaseError(
            f"review base lines {meta['lines_file']} do not match their recorded checksum"
        )
    lines = [json.loads(x) for x in data.decode("utf-8").splitlines() if x.strip()]
    if len(lines) != meta["line_count"]:
        raise BaseError("review base line count does not match")
    return ReviewBase(
        id=meta["id"],
        session_id=meta["session_id"],
        stt_run_id=meta["stt_run_id"],
        created_utc=meta["created_utc"],
        created_by=meta["created_by"],
        line_rule=meta["line_rule"],
        lines_file=meta["lines_file"],
        lines_sha256=meta["lines_sha256"],
        lines=lines,
    )


def preview_lines(vault: SessionVault, run_id: str | None = None) -> tuple[str, list[dict]]:
    """``(run_id, lines)`` the base would freeze now, without writing anything."""
    context, lines = export.assemble(vault, run_id)
    return context["run"]["id"], lines


def create_base(
    vault: SessionVault, clock: Clock, author: str, run_id: str | None = None
) -> ReviewBase:
    """Freeze the current line projection. Fails if a base already exists."""
    d = corrections_dir(vault)
    if (d / BASE_FILE).exists():
        raise BaseError("this session already has a review base")
    run, lines = preview_lines(vault, run_id)
    d.mkdir(exist_ok=True)
    base_id = new_id()
    data = _lines_bytes(lines)
    lines_file = f"lines-{base_id}.jsonl"
    write_new_file(d / lines_file, data)
    base = ReviewBase(
        id=base_id,
        session_id=vault.id,
        stt_run_id=run,
        created_utc=iso_utc(clock.utc_now()),
        created_by=author,
        line_rule=line_rule(),
        lines_file=lines_file,
        lines_sha256=hashlib.sha256(data).hexdigest(),
        lines=lines,
    )
    write_new_file(d / BASE_FILE, (dumps(base.to_meta()) + "\n").encode("utf-8"))
    return base


def orphaned_lines_files(vault: SessionVault) -> list[Path]:
    """Lines files no base refers to (a crash between the two writes)."""
    d = corrections_dir(vault)
    if not d.exists():
        return []
    used = None
    if (d / BASE_FILE).exists():
        used = json.loads((d / BASE_FILE).read_text(encoding="utf-8")).get("lines_file")
    return [p for p in sorted(d.glob("lines-*.jsonl")) if p.name != used]
