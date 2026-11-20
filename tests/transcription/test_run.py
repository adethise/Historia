"""Transcription runs with a deterministic fake STT.

Guards: STT altering or blocking audio, transcripts misattributed between speakers,
duplicated or dropped text at window edges, hallucinated text on silent tracks, and
failed runs that cannot be retried.
"""

import json
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.core.models import ConsentState, ns_to_samples
from historia.core.state import SessionState
from historia.recording.session import RecordingSession
from historia.storage.atomic import sha256_file
from historia.storage.chronicle import Chronicle
from historia.transcription.run import TranscriptionError, transcribe_session
from tests.support.fake_capture import FRAME_NS, FakeControl, Speaker, run
from tests.support.fake_stt import EnergyStt

SR = 48_000


def _captured_session(
    tmp_path: Path, *, chunk_seconds: int = 5
) -> tuple[Chronicle, RecordingSession, dict]:
    clock = FakeClock()
    chronicle = Chronicle.create(tmp_path / "c", "C", clock)
    s = RecordingSession(chronicle, "Night", FakeControl(), clock, chunk_seconds=chunk_seconds)
    a, b, c = Speaker("1", "Alice", 11, 440), Speaker("2", "Bob", 22, 660), Speaker("3", "Cat", 33)
    s.connected([a.member, b.member, c.member])
    for uid in ("1", "2", "3"):
        s.set_consent(uid, ConsentState.CONSENTED)
    s.start()
    marks = {}
    run(s, clock, 1.0)
    marks["a_on"] = s.offset_now() + FRAME_NS
    run(s, clock, 2.0, [a])
    marks["b_on"] = s.offset_now() + FRAME_NS
    run(s, clock, 2.0, [a, b])  # overlap
    run(s, clock, 3.0)
    marks["b2_on"] = s.offset_now() + FRAME_NS
    run(s, clock, 2.0, [b])
    run(s, clock, 1.0)
    assert s.stop() is SessionState.CAPTURED  # Cat never spoke: an all-silence track
    return chronicle, s, marks


def _segments(s: RecordingSession, run_id: str) -> list[dict]:
    path = s.vault.root / "stt" / run_id / "segments.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _audio_hashes(s: RecordingSession) -> dict[str, str]:
    return {str(p): sha256_file(p) for p in sorted(s.vault.root.glob("audio/**/*.ogg"))}


def test_run_produces_attributed_segments_on_session_timeline(tmp_path: Path) -> None:
    chronicle, s, marks = _captured_session(tmp_path)
    before = _audio_hashes(s)
    report = transcribe_session(chronicle, s.id, EnergyStt(), FakeClock())
    assert report.status == "completed"
    assert _audio_hashes(s) == before  # source audio untouched

    segs = _segments(s, report.run_id)
    by_user = {}
    for seg in segs:
        by_user.setdefault(seg["display_name"], []).append(seg)
    assert sorted(by_user) == ["Alice", "Bob"]  # Cat: silent, nothing invented
    assert len(by_user["Alice"]) == 1 and len(by_user["Bob"]) == 2
    tol = ns_to_samples(30_000_000)
    assert abs(by_user["Alice"][0]["start_sample"] - ns_to_samples(marks["a_on"])) <= tol
    assert abs(by_user["Bob"][0]["start_sample"] - ns_to_samples(marks["b_on"])) <= tol
    assert abs(by_user["Bob"][1]["start_sample"] - ns_to_samples(marks["b2_on"])) <= tol
    # Overlap kept: Alice's and Bob's first segments intersect in time.
    a0, b0 = by_user["Alice"][0], by_user["Bob"][0]
    assert (
        a0["start_offset_ns"] < b0["end_offset_ns"] and b0["start_offset_ns"] < a0["end_offset_ns"]
    )
    # Provenance: every segment names its chunks and spans, and they cover it.
    for seg in segs:
        assert seg["source"]
        assert seg["raw_ref"].startswith("raw/")
        covered = sum(
            src["end_sample_in_chunk"] - src["start_sample_in_chunk"] for src in seg["source"]
        )
        assert covered == seg["end_sample"] - seg["start_sample"]
    # Alice's 4 s segment crosses the 5 s chunk boundary.
    assert len(a0["source"]) == 2

    m = s.vault.read_manifest()
    assert m["state"] == "transcribed"
    assert m["current_stt_run"] == report.run_id
    meta = json.loads((s.vault.root / "stt" / report.run_id / "run.json").read_text())
    assert meta["status"] == "completed"
    assert {i["track_id"] for i in meta["inputs"]} == {t["id"] for t in m["tracks"]}
    assert all(c["sha256"] for i in meta["inputs"] for c in i["chunks"])


def test_silent_track_is_never_sent_to_stt(tmp_path: Path) -> None:
    chronicle, s, _ = _captured_session(tmp_path)
    stt = EnergyStt()
    report = transcribe_session(chronicle, s.id, stt, FakeClock())
    assert report.skipped_silent_windows >= 1
    assert stt.calls == 2  # Alice and Bob only


def test_windows_neither_duplicate_nor_cut_segments(tmp_path: Path) -> None:
    chronicle, s, _ = _captured_session(tmp_path)
    one = transcribe_session(chronicle, s.id, EnergyStt(), FakeClock())
    stt = EnergyStt()
    many = transcribe_session(chronicle, s.id, stt, FakeClock(), window_s=2, overlap_s=2)
    assert stt.calls > 2  # really windowed
    whole = [
        (x["display_name"], x["start_sample"], x["end_sample"]) for x in _segments(s, one.run_id)
    ]
    windowed = [
        (x["display_name"], x["start_sample"], x["end_sample"]) for x in _segments(s, many.run_id)
    ]
    assert sorted(windowed) == sorted(whole)


def test_failed_run_is_recorded_and_retry_succeeds(tmp_path: Path) -> None:
    chronicle, s, _ = _captured_session(tmp_path)
    before = _audio_hashes(s)
    failed = transcribe_session(chronicle, s.id, EnergyStt(fail_on_call=2), FakeClock())
    assert failed.status == "failed" and "simulated" in (failed.error or "")
    assert s.vault.read_manifest()["state"] == "transcription_failed"
    retry = transcribe_session(chronicle, s.id, EnergyStt(), FakeClock())
    assert retry.status == "completed" and retry.run_id != failed.run_id
    m = s.vault.read_manifest()
    assert [r["status"] for r in m["stt_runs"]] == ["failed", "completed"]
    old = json.loads((s.vault.root / "stt" / failed.run_id / "run.json").read_text())
    assert old["status"] == "failed"
    assert _audio_hashes(s) == before


def test_tampered_chunk_is_never_transcribed(tmp_path: Path) -> None:
    chronicle, s, _ = _captured_session(tmp_path)
    victim = sorted(s.vault.root.glob("audio/**/*.ogg"))[0]
    data = bytearray(victim.read_bytes())
    data[-1] ^= 0xFF
    victim.write_bytes(bytes(data))
    stt = EnergyStt()
    report = transcribe_session(chronicle, s.id, stt, FakeClock())
    assert report.status == "failed" and "checksum mismatch" in (report.error or "")
    assert stt.calls == 0


def test_cannot_transcribe_while_recording(tmp_path: Path) -> None:
    clock = FakeClock()
    chronicle = Chronicle.create(tmp_path / "c", "C", clock)
    s = RecordingSession(chronicle, "Live", FakeControl(), clock)
    s.connected([Speaker("1", "A", 1).member])
    s.set_consent("1", ConsentState.CONSENTED)
    s.start()
    with pytest.raises(TranscriptionError, match="in use"):
        transcribe_session(chronicle, s.id, EnergyStt(), FakeClock(), lock_timeout=0.1)
    s.stop()
