"""Transcript assembly and export.

Guards: segments misattributed or reordered when tracks merge, overlapping speech
collapsed, lines that cannot be traced to source audio (acceptance scenario 6), and
an interrupted recording presented as complete.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from historia import cli
from historia.capture.port import ConnectionLost, Member
from historia.core.clock import FakeClock
from historia.core.models import ConsentState
from historia.recording.session import RecordingSession
from historia.storage.chronicle import Chronicle
from historia.transcription.export import export_transcript
from historia.transcription.run import transcribe_session
from tests.support.fake_capture import FakeControl, Speaker, run
from tests.support.fake_stt import EnergyStt
from tests.transcription.test_run import _captured_session

GOLDEN_DIALOGUE = """\
**[00:00:01] Alice:** ⇄ speech 1

**[00:00:03] Bob:** ⇄ speech 1

**[00:00:08] Bob:** speech 2
"""


def _transcribed(tmp_path: Path):
    chronicle, s, marks = _captured_session(tmp_path)
    report = transcribe_session(chronicle, s.id, EnergyStt(), FakeClock())
    assert report.status == "completed" and report.export_error is None
    out = s.vault.root / "transcript"
    segs = [json.loads(x) for x in (out / "segments.jsonl").read_text("utf-8").splitlines()]
    return chronicle, s, report, out, segs


def test_export_written_after_transcription(tmp_path: Path) -> None:
    _, s, report, out, segs = _transcribed(tmp_path)
    assert report.transcript_dir == str(out)
    meta = json.loads((out / "export.json").read_text("utf-8"))
    assert meta["stt_run_id"] == report.run_id and meta["segment_count"] == len(segs) == 3
    assert (out / "transcript.md").is_file()


def test_every_segment_is_traceable_to_source(tmp_path: Path) -> None:
    """Acceptance scenario 6: speaker, start/end, source track, source chunk."""
    _, s, _, _, segs = _transcribed(tmp_path)
    tracks = {t["id"]: t for t in s.vault.read_manifest()["tracks"]}
    for seg in segs:
        sp = seg["speaker"]
        assert sp["participant_id"] and sp["discord_user_id"] and sp["display_name"]
        assert seg["start_offset_ns"] < seg["end_offset_ns"]
        assert seg["start_utc"] and seg["end_utc"]
        track = tracks[seg["source"]["track_id"]]
        assert track["participant_id"] == sp["participant_id"]
        chunk_ids = {
            c["id"] for c in s.vault.read_chunks(sp["participant_id"], track["id"]).records
        }
        assert seg["source"]["chunks"]
        assert {c["chunk_id"] for c in seg["source"]["chunks"]} <= chunk_ids
        raw_file, pointer = seg["source"]["stt_raw"].split("#")
        raw = json.loads((s.vault.root / raw_file).read_text("utf-8"))
        index = int(pointer.removeprefix("response.segments[").removesuffix("]"))
        assert raw["response"]["segments"][index]["text"].strip() == seg["text"]


def test_merged_in_time_order_with_overlaps_cross_referenced(tmp_path: Path) -> None:
    _, _, _, _, segs = _transcribed(tmp_path)
    assert [x["start_offset_ns"] for x in segs] == sorted(x["start_offset_ns"] for x in segs)
    names = [x["speaker"]["display_name"] for x in segs]
    assert names == ["Alice", "Bob", "Bob"]
    alice, bob1, bob2 = segs
    assert alice["overlaps_with"] == [bob1["id"]]
    assert bob1["overlaps_with"] == [alice["id"]]
    assert bob2["overlaps_with"] == []


def test_utc_follows_recording_start(tmp_path: Path) -> None:
    _, s, _, _, segs = _transcribed(tmp_path)
    m = s.vault.read_manifest()
    started = datetime.strptime(m["recording_started_utc"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(
        tzinfo=UTC
    )
    seg = segs[0]
    expected = started + timedelta(
        microseconds=(seg["start_offset_ns"] - m["recording_started_offset_ns"]) // 1000
    )
    assert seg["start_utc"] == expected.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    assert seg["start_recording_ns"] == seg["start_offset_ns"] - m["recording_started_offset_ns"]


def test_markdown_dialogue_matches_golden(tmp_path: Path) -> None:
    _, _, _, out, _ = _transcribed(tmp_path)
    md = (out / "transcript.md").read_text("utf-8")
    body = md.split("---\n\n", 1)[1].rsplit("\n---", 1)[0]
    assert body == GOLDEN_DIALOGUE
    assert md.startswith("# Night\n")
    assert "Chronicle: C" in md
    assert "Speakers recorded: Alice, Bob, Cat" in md
    assert "fake-energy" in md


def test_reexport_is_identical_and_older_runs_stay_exportable(tmp_path: Path) -> None:
    chronicle, s, first, out, _ = _transcribed(tmp_path)
    before = (out / "segments.jsonl").read_bytes()
    export_transcript(s.vault, FakeClock())
    assert (out / "segments.jsonl").read_bytes() == before
    second = transcribe_session(chronicle, s.id, EnergyStt(), FakeClock())
    export_transcript(s.vault, FakeClock(), run_id=first.run_id)
    meta = json.loads((out / "export.json").read_text("utf-8"))
    assert meta["stt_run_id"] == first.run_id != second.run_id


def test_interrupted_session_and_exclusions_are_explicit(tmp_path: Path) -> None:
    clock = FakeClock()
    chronicle = Chronicle.create(tmp_path / "c", "Thousands", clock)
    s = RecordingSession(chronicle, "Night *2*", FakeControl(), clock, chunk_seconds=5)
    a = Speaker("1", "Ali_ce", 11)
    s.connected([a.member, Member("2", "Dana")])
    s.set_consent("1", ConsentState.CONSENTED)
    s.set_consent("2", ConsentState.EXCLUDED)
    s.start()
    run(s, clock, 0.5)
    run(s, clock, 1.5, [a])
    run(s, clock, 0.5)
    s.handle(ConnectionLost(s.offset_now(), "voice closed"))
    transcribe_session(chronicle, s.id, EnergyStt(), FakeClock())
    md = (s.vault.root / "transcript" / "transcript.md").read_text("utf-8")
    assert md.startswith("# Night \\*2\\*\n")
    assert "ended unexpectedly (bot disconnect)" in md
    assert "Not recorded: Dana (excluded)" in md
    assert "**[00:00:00] Ali\\_ce:** speech 1" in md


def test_cli_export(tmp_path: Path, capsys) -> None:
    chronicle, s, _, out, _ = _transcribed(tmp_path)
    (out / "transcript.md").unlink()
    assert cli.main(["export", "--chronicle", str(chronicle.root), "--session", s.id]) == 0
    assert (out / "transcript.md").is_file()
    assert "transcript.md" in capsys.readouterr().out
