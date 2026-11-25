"""Comparison runs (ADR 0010): extra STT runs kept beside the transcript run.

Guards: an extra run replacing the transcript or moving corrections, a run claiming
more glossary effect than it had (hotword truncation), and a transcription hinted
with names (it drops speech: docs/plans/phase-2-hint-evaluation.md).
"""

import hashlib
from pathlib import Path

from historia.core.clock import FakeClock
from historia.review.session import ReviewSession
from historia.transcription.run import transcribe_session
from historia.transcription.whisper import FasterWhisperStt
from tests.support.fake_stt import EnergyStt
from tests.support.review import FIXTURE_SCRIPT, ScriptedStt, scripted_session

ME = "Ana"
SCRIPT = FIXTURE_SCRIPT[:4]  # Alice, Bob, Alice, Bob


def _texts_by_track(script: list[tuple[str, str]]) -> list[str]:
    return [t for name in ("Alice", "Bob", "Cat") for who, t in script if who == name]


def test_comparison_run_never_replaces_the_transcript(tmp_path: Path) -> None:
    chronicle, vault = scripted_session(tmp_path, SCRIPT)
    with ReviewSession(vault, FakeClock()) as r:
        r.mark_reviewed(r.lines()[1].id, True, ME)
        before = [(x.id, x.text, x.reviewed) for x in r.lines()]
    manifest = vault.read_manifest()
    transcript = hashlib.sha256((vault.root / "transcript/segments.jsonl").read_bytes()).digest()
    heard = [("Alice", "Seryn ouvre la porte du vaisseau"), *SCRIPT[1:]]
    report = transcribe_session(
        chronicle, vault.id, ScriptedStt(_texts_by_track(heard)), FakeClock(), purpose="comparison"
    )
    assert report.status == "completed" and report.transcript_dir is None
    after = vault.read_manifest()
    assert after["current_stt_run"] == manifest["current_stt_run"] != report.run_id
    assert after["state"] == "transcribed"
    assert after["stt_runs"][-1]["purpose"] == "comparison"
    assert (
        hashlib.sha256((vault.root / "transcript/segments.jsonl").read_bytes()).digest()
        == transcript
    )
    with ReviewSession(vault, FakeClock()) as r:
        assert [(x.id, x.text, x.reviewed) for x in r.lines()] == before


def test_failed_comparison_run_keeps_the_session_transcribed(tmp_path: Path) -> None:
    chronicle, vault = scripted_session(tmp_path, SCRIPT)
    report = transcribe_session(
        chronicle, vault.id, EnergyStt(fail_on_call=1), FakeClock(), purpose="comparison"
    )
    assert report.status == "failed"
    m = vault.read_manifest()
    assert m["state"] == "transcribed" and m["current_stt_run"] != report.run_id


class _Tokenizer:
    def encode(self, text: str, add_special_tokens: bool = True):
        class _E:
            ids = text.split()

        return _E()


class _Model:
    hf_tokenizer = _Tokenizer()
    max_length = 448


def test_hotword_truncation_and_prompt_scope_are_recorded() -> None:
    stt = FasterWhisperStt(
        model="tiny",
        device="cpu",
        hotwords=" ".join(["Seryn"] * 300),
        initial_prompt="Seryn, Marata.",
        prompt_source={"glossary_revision": 7},
    )
    stt._model = _Model()
    g = stt.describe()["guidance"]
    assert g["source"] == {"glossary_revision": 7}
    assert g["hotwords"]["tokens"] == 300 and g["hotwords"]["token_limit"] == 223
    assert g["hotwords"]["truncated"] is True
    assert "first 30 s" in g["initial_prompt"]["scope"]
    plain = FasterWhisperStt(model="tiny", device="cpu")
    assert plain.describe()["guidance"] is None


def test_transcription_is_never_hinted(tmp_path: Path, monkeypatch) -> None:
    """Checkpoint decision (2026-11-25): no setting passes names to a transcription,
    even when the glossary has entries."""
    import pytest

    from historia import cli
    from historia.review.glossary import Glossary
    from historia.transcription import whisper

    chronicle, vault = scripted_session(tmp_path, SCRIPT)
    glossary = Glossary(chronicle, FakeClock(), tmp_path / "mirror")
    glossary.add_entry("Seryn", ME)
    seen: dict = {}

    def fake(**kw):
        seen.update(kw)
        return ScriptedStt(_texts_by_track(SCRIPT))

    monkeypatch.setattr(whisper, "FasterWhisperStt", fake)
    args = ["transcribe", "--chronicle", str(chronicle.root), "--session", vault.id]
    assert cli.main(args) == 0
    assert not {"hotwords", "initial_prompt"} & seen.keys()
    for flag in (["--glossary-hotwords"], ["--hotwords", "Seryn"]):
        with pytest.raises(SystemExit):
            cli.main([*args, *flag])
