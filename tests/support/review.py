"""Synthetic reviewable sessions and the raw-evidence guard for Phase 2 tests.

All text is invented (no real session content). The audio is the tone session
from ``tests/transcription/test_run.py``: Alice speaks, then Alice and Bob overlap,
then Bob speaks again; Cat's track is silent.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import numpy as np

from historia.core.clock import FakeClock
from historia.storage.vault import SessionVault
from historia.transcription.run import transcribe_session
from historia.transcription.types import SttOutput, SttSegment, SttWord
from tests.support.fake_stt import EnergyStt

#: Segment texts in transcription order: Alice's track first, then Bob's two.
DEFAULT_TEXTS = [
    "Sérine ouvre la porte du vaisseau",
    "on passe en hyperespace avec Maratha",
    "demain on court un marathon",
]


class ScriptedStt(EnergyStt):
    """EnergyStt timing, with scripted text and evenly spread word timestamps."""

    def __init__(self, texts: list[str] | None = None, **kw: Any):
        super().__init__(**kw)
        self.texts = list(texts or DEFAULT_TEXTS)
        self._next = 0

    def describe(self) -> dict[str, Any]:
        return {"provider": "fake-scripted", "model": "none", "settings": {}}

    def transcribe(self, audio: np.ndarray, progress: Any = None) -> SttOutput:
        out = super().transcribe(audio, progress)
        segments = []
        for seg in out.segments:
            text = self.texts[self._next % len(self.texts)]
            self._next += 1
            words = text.split()
            step = (seg.end_s - seg.start_s) / len(words)
            ws = tuple(
                SttWord(seg.start_s + i * step, seg.start_s + (i + 1) * step, " " + w, 0.9)
                for i, w in enumerate(words)
            )
            segments.append(SttSegment(seg.start_s, seg.end_s, " " + text, -0.2, 0.01, ws))
        raw = {"segments": [{"start": s.start_s, "end": s.end_s, "text": s.text} for s in segments]}
        return SttOutput(segments, "fr", 1.0, raw)


def reviewable_session(tmp_path: Path, texts: list[str] | None = None):
    """A captured, transcribed synthetic session: ``(chronicle, vault)``."""
    from tests.transcription.test_run import _captured_session

    chronicle, s, _ = _captured_session(tmp_path)
    report = transcribe_session(chronicle, s.id, ScriptedStt(texts), FakeClock())
    assert report.status == "completed" and report.export_error is None
    return chronicle, s.vault


def evidence_hashes(vault: SessionVault) -> dict[str, str]:
    """sha256 of every file review must never write: audio, STT runs, the manifest,
    the audit log, and (once it exists) the frozen review base."""
    root = vault.root
    paths = [
        *root.glob("audio/**/*"),
        *root.glob("stt/**/*"),
        root / "manifest.json",
        root / "audit.jsonl",
        *root.glob("corrections/base.json"),
        *root.glob("corrections/lines-*.jsonl"),
    ]
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(paths)
        if p.is_file()
    }


def assert_evidence_unchanged(vault: SessionVault, before: dict[str, str]) -> None:
    after = evidence_hashes(vault)
    changed = sorted(k for k in before if after.get(k) != before[k])
    assert not changed, f"review modified evidence: {changed}"
