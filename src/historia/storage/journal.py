"""Append-only JSONL journals (audit.jsonl, chunks.jsonl): the source of truth.

Each append is flushed and fsynced before returning, so an acknowledged entry
survives a crash. A crash mid-append can leave one torn final line; readers skip it
and report it rather than failing.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def append_jsonl(path: Path, obj: dict[str, Any]) -> None:
    """Append one record. A torn last line (crash mid-append) is first terminated,
    so the new record never merges into it; the torn line stays, reported as bad."""
    line = (dumps(obj) + "\n").encode("utf-8")
    with path.open("a+b") as f:
        f.seek(0, os.SEEK_END)
        if f.tell() > 0:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                line = b"\n" + line
            f.seek(0, os.SEEK_END)
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


@dataclass
class JournalRead:
    records: list[dict[str, Any]] = field(default_factory=list)
    torn_tail: bool = False
    bad_lines: list[int] = field(default_factory=list)


def read_jsonl(path: Path) -> JournalRead:
    result = JournalRead()
    if not path.exists():
        return result
    raw = path.read_bytes()
    lines = raw.split(b"\n")
    last_index = len(lines) - 1
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            result.records.append(json.loads(line))
        except (json.JSONDecodeError, UnicodeDecodeError):
            if i == last_index:  # no trailing newline: interrupted append
                result.torn_tail = True
            else:
                result.bad_lines.append(i + 1)
    return result
