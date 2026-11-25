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
            # A word written "?word" is emitted as "word" with a low probability.
            raw_words = text.split()
            words = [w.lstrip("?") for w in raw_words]
            text = " ".join(words)
            step = (seg.end_s - seg.start_s) / len(words)
            ws = tuple(
                SttWord(
                    seg.start_s + i * step,
                    seg.start_s + (i + 1) * step,
                    " " + w,
                    0.1 if raw.startswith("?") else 0.9,
                )
                for i, (w, raw) in enumerate(zip(words, raw_words, strict=True))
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


SILENCE_S = 3.5  # longer than export.PAUSE_NS


def scripted_session(tmp_path: Path, script: list[tuple[str, str]]):
    """A transcribed session with one speech burst per ``(speaker, text)`` line.

    Speakers are "Alice", "Bob" or "Cat". Each line is 1 s of speech followed by
    a pause long enough to end a transcript line (ADR 0012), so every line becomes
    exactly one transcript line with that speaker and text. Returns
    ``(chronicle, vault)``.
    """
    from historia.core.models import ConsentState
    from historia.core.state import SessionState
    from historia.recording.session import RecordingSession
    from historia.storage.chronicle import Chronicle
    from tests.support.fake_capture import FakeControl, Speaker, run

    clock = FakeClock()
    chronicle = Chronicle.create(tmp_path / "c", "C", clock)
    s = RecordingSession(chronicle, "Night", FakeControl(), clock, chunk_seconds=5)
    people = {
        "Alice": Speaker("1", "Alice", 11, 440),
        "Bob": Speaker("2", "Bob", 22, 660),
        "Cat": Speaker("3", "Cat", 33, 550),
    }
    s.connected([p.member for p in people.values()])
    for uid in ("1", "2", "3"):
        s.set_consent(uid, ConsentState.CONSENTED)
    s.start()
    run(s, clock, 1.0)
    for speaker, _ in script:  # "Alice+Bob": both speak at once (overlap, or bleed)
        run(s, clock, 1.0, [people[n] for n in speaker.split("+")])
        run(s, clock, SILENCE_S)
    assert s.stop() is SessionState.CAPTURED
    # Tracks are transcribed in order Alice, Bob, Cat; each track's lines in time order.
    texts = [t for name in ("Alice", "Bob", "Cat") for who, t in script if name in who.split("+")]
    report = transcribe_session(chronicle, s.id, ScriptedStt(texts), FakeClock())
    assert report.status == "completed", report.error
    return chronicle, s.vault


#: The Phase 2 fixture conversation (invented). Covers the plan's cases.
FIXTURE_SCRIPT = [
    ("Alice", "Sérine ouvre la porte du vaisseau"),
    ("Bob", "on passe en hyperespace check le warp drive"),
    ("Alice", "la sérine est un acide aminé"),  # the ordinary word, legitimately
    ("Bob", "Maratha est sur la carte"),
    ("Cat", "on court un marathon demain matin"),  # literally a marathon
    ("Alice", "Tech nous attend au hangar"),  # Tech Tina, nickname cut short
    ("Bob", "Sérine et Tech Tina arrivent"),
    ("Cat", "Seryn a raison"),
    ("Bob", "direction marathon avec Sérine"),  # Marata misheard as marathon
    ("Alice", "Vugim attaque"),
    ("Bob", "Wugim recule"),
    ("Cat", "Vouguim tombe"),
    ("Alice", "on parle sur Discord ce soir"),  # the app, said for real
]
