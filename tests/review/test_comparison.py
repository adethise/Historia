"""Glossary comparison runs and alternative readings (ADR 0010).

Guards: a glossary-guided run replacing the transcript or moving corrections, a
run claiming more glossary effect than it had (hotword truncation), and a
hypothesis entering the transcript without a reviewer's click.
"""

import hashlib
from pathlib import Path

from historia.core.clock import FakeClock
from historia.review.session import ReviewSession
from historia.review.suggestions import alt_readings, comparison_runs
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
        assert [x["id"] for x in comparison_runs(r)] == [report.run_id]
        alts = alt_readings(r, report.run_id)
        first = r.lines()[0]
        assert list(alts) == [first.id]  # only where the runs disagree
        assert alts[first.id].text == "Seryn ouvre la porte du vaisseau"
        assert first.text == "Sérine ouvre la porte du vaisseau"  # nothing applied
        r.dismiss(alts[first.id].key, ME)
    with ReviewSession(vault, FakeClock()) as r:
        assert alt_readings(r, report.run_id) == {}  # dismissal survives restart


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


def test_explicit_hotword_list_makes_a_comparison_run_without_the_glossary(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Evaluation (2026-11-23): a run hinted with a short, explicit list of names.
    Guard: the list must not touch the glossary (a copy shares its per-user mirror)."""
    from historia import cli
    from historia.transcription import whisper

    chronicle, vault = scripted_session(tmp_path, SCRIPT)
    seen: dict = {}

    def fake(**kw):
        seen.update(kw)
        return ScriptedStt(_texts_by_track(SCRIPT))

    monkeypatch.setattr(whisper, "FasterWhisperStt", fake)
    glossary_dir = chronicle.root / "glossary"
    before = sorted(p.name for p in glossary_dir.glob("*")) if glossary_dir.exists() else []
    args = ["transcribe", "--chronicle", str(chronicle.root), "--session", vault.id]
    code = cli.main([*args, "--hotwords", "Skorn, Vugim , Aube d'Or, Skorn"])
    assert code == 0
    assert seen["hotwords"] == "Skorn Vugim Aube d'Or"
    assert seen["prompt_source"] == {"explicit_list": ["Skorn", "Vugim", "Aube d'Or"]}
    assert "3 listed name(s) as hotwords" in capsys.readouterr().out
    after = sorted(p.name for p in glossary_dir.glob("*")) if glossary_dir.exists() else []
    assert after == before
    with ReviewSession(vault, FakeClock(), write=False) as r:
        runs = comparison_runs(r)
    assert len(runs) == 1 and vault.read_manifest()["current_stt_run"] != runs[0]["id"]
    try:
        cli.main([*args, "--hotwords", "Skorn", "--glossary-hotwords"])
    except SystemExit as e:
        assert "not both" in str(e)
    else:
        raise AssertionError("both options were accepted")
