"""Evaluation harness against reviewed text (design study N5).

Guards: adopting an STT change without measuring it, losing failed experiments,
and a reference set that silently includes unreviewed or unclear lines.
"""

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from historia import cli
from historia.core.clock import FakeClock
from historia.evaluation.harness import baseline_report, record, reference_lines, run_experiment
from historia.review.flags import create_audit_sample
from historia.review.glossary import Glossary
from historia.review.session import ReviewSession
from historia.transcription.types import STT_SAMPLE_RATE, SttOutput, SttSegment, SttWord
from tests.support.review import FIXTURE_SCRIPT, scripted_session

ME = "Ana"


class EchoStt:
    """Hears ``text`` spread evenly over whatever audio it gets."""

    def __init__(self, text: str, fail: bool = False):
        self.text, self.fail = text, fail
        self.calls = 0

    def describe(self) -> dict[str, Any]:
        return {"provider": "fake-echo", "model": "none"}

    def transcribe(self, audio: np.ndarray, progress: Any = None) -> SttOutput:
        self.calls += 1
        if self.fail:
            raise RuntimeError("GPU fell over")
        dur = len(audio) / STT_SAMPLE_RATE
        ws = self.text.split()
        step = dur / len(ws)
        words = tuple(SttWord(i * step, (i + 1) * step, " " + w, 0.9) for i, w in enumerate(ws))
        return SttOutput([SttSegment(0, dur, self.text, -0.1, 0.01, words)], "fr", 1.0, {})


@pytest.fixture
def reviewed(tmp_path: Path):
    chronicle, vault = scripted_session(tmp_path, FIXTURE_SCRIPT)
    glossary = Glossary(chronicle, FakeClock(), tmp_path / "appdata")
    glossary.add_entry("Seryn", "character", ME, variants=["Sérine"])
    with ReviewSession(vault, FakeClock()) as r:
        lines = r.lines()
        r.correct_text(lines[0].id, "Seryn ouvre la porte du vaisseau", ME)
        r.mark_reviewed(lines[1].id, True, ME)  # confirmed as heard
        r.mark_reviewed(lines[7].id, True, ME)  # "Seryn a raison", confirmed
        r.mark_unclear(lines[2].id, "inaudible", ME)
        r.mark_reviewed(lines[2].id, True, ME)  # reviewed but unclear: not reference
        create_audit_sample(r, ME, size=3, seed=1)
    return chronicle, vault, glossary


def test_reference_lines_are_reviewed_or_corrected_and_clear(reviewed) -> None:
    _, vault, _ = reviewed
    with ReviewSession(vault, FakeClock(), write=False) as r:
        refs = reference_lines(r)
    assert [x.reference for x in refs] == [
        "Seryn ouvre la porte du vaisseau",
        "on passe en hyperespace check le warp drive",
        "Seryn a raison",
    ]
    assert [x.confirmed_unchanged for x in refs] == [False, True, True]
    assert refs[0].raw == "Sérine ouvre la porte du vaisseau"


def test_baseline_report_scores_the_base_run(reviewed) -> None:
    chronicle, vault, glossary = reviewed
    with ReviewSession(vault, FakeClock(), write=False) as r:
        rep = baseline_report(r, glossary)
    ref = rep["reference"]
    assert ref["lines"] == 3 and ref["wer"]["substitutions"] == 1
    assert ref["wer"]["reference"] == 6 + 8 + 3
    (seryn,) = ref["names"]
    assert (seryn["in_reference"], seryn["in_hypothesis"], seryn["hits"]) == (2, 1, 1)
    assert rep["effort"]["by_kind"]["reviewed"] == 3 and rep["audit_sample"]["size"] == 3
    path = record(chronicle.root, rep)
    assert json.loads(path.read_text("utf-8").splitlines()[-1])["kind"] == "baseline"


def test_experiment_scores_damage_and_is_journaled(reviewed) -> None:
    chronicle, vault, glossary = reviewed
    stt = EchoStt("Seryn a raison")
    with ReviewSession(vault, FakeClock(), write=False) as r:
        result = run_experiment(r, glossary, stt, "echo", FakeClock(), context_s=4)
    assert result["status"] == "completed" and stt.calls == 3
    assert result["damage"]["confirmed_lines"] == 2
    path = record(chronicle.root, result)
    saved = json.loads(path.read_text("utf-8").splitlines()[-1])
    assert saved["name"] == "echo" and "_lines" not in saved
    lines = (chronicle.root / "evaluation" / saved["lines_file"]).read_text("utf-8")
    assert len(lines.splitlines()) == 3


def test_failed_experiment_is_still_recorded(reviewed) -> None:
    chronicle, vault, glossary = reviewed
    with ReviewSession(vault, FakeClock(), write=False) as r:
        result = run_experiment(r, glossary, EchoStt("x", fail=True), "broken", FakeClock())
    assert result["status"] == "failed" and "GPU fell over" in result["error"]
    path = record(chronicle.root, result)
    assert json.loads(path.read_text("utf-8").splitlines()[-1])["status"] == "failed"


def test_cli_baseline(reviewed, capsys) -> None:
    chronicle, vault, _ = reviewed
    code = cli.main(["eval", "baseline", "--chronicle", str(chronicle.root), "--session", vault.id])
    assert code == 0
    out = capsys.readouterr().out
    assert "reference: 3 lines" in out and "Recorded in" in out


@pytest.mark.slow
def test_real_model_experiment_records_hotword_guidance(tmp_path: Path) -> None:
    """Tiny Whisper on synthetic English speech: plain vs glossary hotwords, scored
    against reviewed text, with the hotwords' real token count recorded."""
    from historia.core.models import ConsentState
    from historia.recording.session import RecordingSession
    from historia.storage.chronicle import Chronicle
    from historia.transcription.run import transcribe_session
    from historia.transcription.whisper import FasterWhisperStt
    from tests.support.audio import ogg_packets
    from tests.support.fake_capture import FakeControl, Speaker, play, run

    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "speech"
    clock = FakeClock()
    chronicle = Chronicle.create(tmp_path / "c", "C", clock)
    s = RecordingSession(chronicle, "Speech", FakeControl(), clock, chunk_seconds=5)
    a = Speaker("1", "Alice", 11)
    s.connected([a.member])
    s.set_consent("1", ConsentState.CONSENTED)
    s.start()
    run(s, clock, 1.0)
    play(s, clock, a, ogg_packets(fixtures / "a_dragon.ogg"))
    run(s, clock, 1.0)
    s.stop()
    assert (
        transcribe_session(
            chronicle, s.id, FasterWhisperStt("tiny", "cpu", language="en"), FakeClock()
        ).status
        == "completed"
    )
    glossary = Glossary(chronicle, FakeClock(), tmp_path / "appdata")
    glossary.add_entry("Smaug", "character", ME)
    with ReviewSession(s.vault, FakeClock()) as r:
        line = r.lines()[0]
        r.correct_text(line.id, "The dragon sleeps beneath the mountain.", ME)  # may be a no-op
        r.mark_reviewed(line.id, True, ME)
        results = {}
        for name, hot in (("plain", None), ("hotwords", "Smaug")):
            stt = FasterWhisperStt(
                "tiny",
                "cpu",
                language="en",
                hotwords=hot,
                prompt_source={"glossary_revision": glossary.revision},
            )
            results[name] = run_experiment(r, glossary, stt, name, FakeClock(), context_s=8)
    assert all(x["status"] == "completed" for x in results.values())
    guidance = results["hotwords"]["stt"]["guidance"]["hotwords"]
    assert guidance["text"] == "Smaug" and guidance["tokens"] >= 1 and not guidance["truncated"]
    assert results["plain"]["stt"]["guidance"] is None
    assert results["plain"]["lines_scored"] == 1
    assert results["plain"]["reference"]["wer"]["rate"] is not None
