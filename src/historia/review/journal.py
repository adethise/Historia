"""The correction journal: ``corrections/corrections.jsonl`` (ADR 0009).

Append-only, one fsynced event per line (``storage.journal``). A torn last line
from a crash is reported and ignored; the next append starts on a fresh line.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from historia.storage.journal import JournalRead, append_jsonl, read_jsonl

CORRECTIONS_FILE = "corrections.jsonl"
SCHEMA_VERSION = 1


class CorrectionJournal:
    def __init__(self, path: Path):
        self.path = path

    def read(self) -> JournalRead:
        return read_jsonl(self.path)

    def append(self, event: dict[str, Any]) -> None:
        append_jsonl(self.path, event)
