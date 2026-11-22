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


S = 1_000_000_000  # ns per second
CHUNK = 30 * 48_000


def _word(text: str, start_s: float, end_s: float) -> dict:
    return {
        "text": text,
        "probability": 0.9,
        "start_offset_ns": round(start_s * S),
        "end_offset_ns": round(end_s * S),
    }


def _stt_segment(words: list[dict], start_s: float, end_s: float) -> dict:
    """A run segment on a track whose 30 s chunks start at sample 0."""
    start, end = round(start_s * 48_000), round(end_s * 48_000)
    first, last = start // CHUNK, (end - 1) // CHUNK
    return {
        "id": "7b417f87-d030-5f04-a49d-b289010b0e45",
        "start_sample": start,
        "start_offset_ns": round(start_s * S),
        "end_offset_ns": round(end_s * S),
        "text": "".join(w["text"] for w in words).strip(),
        "words": words,
        "source": [
            {
                "chunk_id": f"c{k}",
                "path": f"audio/p/t/{k + 1:06d}.ogg",
                "start_sample_in_chunk": max(start, k * CHUNK) - k * CHUNK,
                "end_sample_in_chunk": min(end, (k + 1) * CHUNK) - k * CHUNK,
            }
            for k in range(first, last + 1)
        ],
    }


def test_segment_spanning_a_long_pause_becomes_separate_lines() -> None:
    """Real session 2026-11-21: Whisper joined speech across VAD-removed silence, so
    one line spanned up to 45 s and sorted ahead of replies made in its pauses."""
    from historia.transcription.export import split_segment

    seg = _stt_segment(
        [_word(" Ah", 25.0, 25.3), _word(" bon", 25.3, 25.6), _word(" oui", 41.0, 41.4)],
        25.0,
        41.4,
    )
    first, second = split_segment(seg)
    assert (first["text"], second["text"]) == ("Ah bon", "oui")
    assert (first["start_offset_ns"], first["end_offset_ns"]) == (25 * S, round(25.6 * S))
    assert (second["start_offset_ns"], second["end_offset_ns"]) == (41 * S, round(41.4 * S))
    assert len({first["id"], second["id"], seg["id"]}) == 3
    assert split_segment(seg)[1]["id"] == second["id"]  # deterministic
    # Exact source spans: the first line is in chunk 1, the second in chunk 2.
    assert first["chunks"] == [
        seg["source"][0]
        | {"start_sample_in_chunk": 25 * 48_000, "end_sample_in_chunk": 25.6 * 48_000}
    ]
    assert second["chunks"] == [
        seg["source"][1]
        | {"start_sample_in_chunk": 11 * 48_000, "end_sample_in_chunk": round(11.4 * 48_000)}
    ]


def test_short_pauses_keep_the_segment_whole() -> None:
    from historia.transcription.export import split_segment

    seg = _stt_segment(
        [_word(" on", 5.0, 5.2), _word(" y", 6.0, 6.2), _word(" va", 7.0, 7.3)], 5, 7.3
    )
    (line,) = split_segment(seg)
    assert line["id"] == seg["id"] and line["text"] == seg["text"]
    assert line["end_offset_ns"] == seg["end_offset_ns"]


def test_stretched_word_does_not_hide_a_pause() -> None:
    """A word 'lasting' 12 s had the silence after it folded in at a VAD seam."""
    from historia.transcription.export import MAX_WORD_NS, split_segment

    seg = _stt_segment(
        [_word(" donc", 2.0, 2.3), _word(" voilà", 2.3, 14.5), _word(" ok", 15.0, 15.2)], 2, 15.2
    )
    first, second = split_segment(seg)
    assert first["end_offset_ns"] == round(2.3 * S) + MAX_WORD_NS
    assert second["text"] == "ok"
    assert first["words"][1]["end_offset_ns"] == round(14.5 * S)  # word evidence unchanged


def test_split_never_cuts_a_word() -> None:
    """Real session: a line ended with "qu" and the next began with "'on"."""
    from historia.transcription.export import split_segment

    seg = _stt_segment(
        [
            _word(" oui", 1.0, 1.2),
            _word(" qu", 1.3, 1.5),
            _word("'on", 4.0, 4.2),
            _word(" sait", 4.2, 4.5),
        ],
        1.0,
        4.5,
    )
    first, second = split_segment(seg)
    assert (first["text"], second["text"]) == ("oui", "qu'on sait")
    assert second["start_offset_ns"] == 4 * S  # starts at its own first word, not at "qu"
    assert [w["text"] for w in first["words"] + second["words"]] == [" oui", " qu", "'on", " sait"]


def test_lone_word_piece_joins_the_next_line_without_stretching_it() -> None:
    """Real session: a lone "qu" 3 minutes before "'on ..." made a 205 s line."""
    from historia.transcription.export import split_segment

    seg = _stt_segment(
        [_word(" qu", 10.0, 10.3), _word("'on", 200.0, 200.2), _word(" sait", 200.2, 200.5)],
        10,
        200.5,
    )
    (line,) = split_segment(seg)
    assert line["text"] == "qu'on sait"
    assert (line["start_offset_ns"], line["end_offset_ns"]) == (200 * S, round(200.5 * S))
    assert line["id"] != seg["id"]  # its span differs from the STT segment's


def test_split_lines_reorder_dialogue_and_stay_traceable(tmp_path: Path) -> None:
    """Bob's reply inside Alice's pause sorts between her two lines, not after both."""
    _, s, report, out, segs = _transcribed(tmp_path)
    run_segments = s.vault.root / "stt" / report.run_id / "segments.jsonl"
    rows = [json.loads(x) for x in run_segments.read_text("utf-8").splitlines()]
    alice = next(r for r in rows if r["display_name"] == "Alice")
    bob = next(r for r in rows if r["display_name"] == "Bob")
    a0, b0 = alice["start_offset_ns"], bob["start_offset_ns"]
    # Pretend Alice's segment ran on past Bob's line, with a pause around it.
    alice["end_offset_ns"] = bob["end_offset_ns"] + 3 * S
    alice["words"] = [
        {"text": " before", "probability": 1, "start_offset_ns": a0, "end_offset_ns": b0 - S // 2},
        {
            "text": " after",
            "probability": 1,
            "start_offset_ns": bob["end_offset_ns"] + 2 * S,
            "end_offset_ns": bob["end_offset_ns"] + 3 * S,
        },
    ]
    run_segments.write_text("".join(json.dumps(r) + "\n" for r in rows), "utf-8")
    export_transcript(s.vault, FakeClock())
    segs = [json.loads(x) for x in (out / "segments.jsonl").read_text("utf-8").splitlines()]
    order = [(x["speaker"]["display_name"], x["text"]) for x in segs]
    assert order[:3] == [("Alice", "before"), ("Bob", bob["text"]), ("Alice", "after")]
    assert segs[0]["stt_segment_id"] == segs[2]["stt_segment_id"] == alice["id"]
    assert segs[0]["overlaps_with"] == [] and segs[2]["overlaps_with"] == []


def test_cli_export(tmp_path: Path, capsys) -> None:
    chronicle, s, _, out, _ = _transcribed(tmp_path)
    (out / "transcript.md").unlink()
    assert cli.main(["export", "--chronicle", str(chronicle.root), "--session", s.id]) == 0
    assert (out / "transcript.md").is_file()
    assert "transcript.md" in capsys.readouterr().out
