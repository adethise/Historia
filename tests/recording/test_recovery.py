"""Startup recovery. Guards: a crash losing more than the open chunk's unflushed
second, a recovered session claiming to be complete, and recovery touching a session
that is still recording.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from historia.capture.ogg import read_pages, salvage_opus
from historia.core.clock import FakeClock
from historia.core.models import ConsentState
from historia.core.state import SessionState
from historia.recording.recovery import recover_all, recover_session, sessions_needing_recovery
from historia.recording.session import RecordingSession
from historia.storage.chronicle import Chronicle
from tests.support.audio import decode_ogg
from tests.support.fake_capture import FakeControl, Speaker, run

CHILD = Path(__file__).resolve().parents[1] / "support" / "crash_child.py"
SR = 48_000


@pytest.fixture
def chronicle(tmp_path: Path) -> Chronicle:
    return Chronicle.create(tmp_path / "c", "C", FakeClock())


def _crash_mid_chunk(chronicle: Chronicle) -> str:
    """Run a recorder in a child process and kill it abruptly mid-chunk."""
    proc = subprocess.Popen(
        [sys.executable, str(CHILD), str(chronicle.root)], stdout=subprocess.PIPE, text=True
    )
    assert proc.stdout is not None
    session_id = proc.stdout.readline().strip()
    assert proc.stdout.readline().strip() == "ready"
    proc.kill()  # TerminateProcess: no finally blocks, no flush, no cleanup
    proc.wait(timeout=10)
    return session_id


def test_kill_mid_chunk_then_recover(chronicle: Chronicle) -> None:
    sid = _crash_mid_chunk(chronicle)
    assert [s.state for s in sessions_needing_recovery(chronicle)] == ["recording"]

    report = recover_session(chronicle, sid, FakeClock())
    assert report.skipped is None
    assert (report.previous_state, report.new_state) == ("recording", "interrupted")
    assert report.verified == 1  # chunk 1 committed before the kill
    assert report.failed == []
    assert len(report.salvaged) == 1
    path, samples = report.salvaged[0]
    # 2.3 s were in the open chunk; pages are fsynced every 1 s, so 2 s survive.
    assert samples == 2 * SR

    vault = chronicle.open_session_vault(sid)
    m = vault.read_manifest()
    assert m["state"] == "interrupted"
    assert m["stop_reason"] == "app_crash"
    track = m["tracks"][0]
    assert track["close_reason"] == "recovered"
    c1, c2 = track["chunks"]
    assert (c1["status"], c2["status"]) == ("committed", "recovered")
    assert c2["start_sample"] == c1["start_sample"] + c1["sample_count"]
    assert c2["start_inferred"] is True
    assert track["end_sample"] == c2["start_sample"] + c2["sample_count"]
    # Both chunks play, with exactly the recorded lengths.
    for c in (c1, c2):
        assert len(decode_ogg(vault.root / c["path"])) == c["sample_count"]
        assert vault.verify_chunk(c)
    # The raw partial is kept as evidence.
    assert vault.partial_chunk_files()
    events = [r["event"] for r in vault.read_audit().records]
    assert events[-1] == "recovered"


def test_recovery_is_idempotent(chronicle: Chronicle) -> None:
    sid = _crash_mid_chunk(chronicle)
    recover_session(chronicle, sid, FakeClock())
    vault = chronicle.open_session_vault(sid)
    before = vault.read_manifest()
    second = recover_session(chronicle, sid, FakeClock())
    assert second.skipped and "nothing to recover" in second.skipped
    assert vault.read_manifest() == before
    assert sessions_needing_recovery(chronicle) == []


def test_live_session_is_never_touched(chronicle: Chronicle) -> None:
    clock = FakeClock()
    s = RecordingSession(chronicle, "Live", FakeControl(), clock, chunk_seconds=5)
    a = Speaker("1", "Alice", 11)
    s.connected([a.member])
    s.set_consent("1", ConsentState.CONSENTED)
    s.start()
    run(s, clock, 2.0, [a])
    reports = recover_all(chronicle, FakeClock(), lock_timeout=0.2)
    assert [r.skipped for r in reports] == ["in use by a running recorder"]
    assert s.vault.read_manifest()["state"] == "recording"
    assert s.stop() is SessionState.CAPTURED


def test_unindexed_committed_chunk_is_adopted(chronicle: Chronicle) -> None:
    clock = FakeClock()
    s = RecordingSession(chronicle, "Torn", FakeControl(), clock, chunk_seconds=5)
    a = Speaker("1", "Alice", 11)
    s.connected([a.member])
    s.set_consent("1", ConsentState.CONSENTED)
    s.start()
    run(s, clock, 11.0, [a])  # chunks 1 and 2 committed
    pid = s.roster.entry("1").participant.id
    tid = s.manifest()["tracks"][0]["id"]
    index = s.vault.track_dir(pid, tid) / "chunks.jsonl"
    lines = index.read_text(encoding="utf-8").splitlines()
    index.write_text(lines[0] + "\n" + lines[1][:40], encoding="utf-8")  # torn 2nd entry
    s._lock.release()  # simulate the process dying here

    report = recover_session(chronicle, s.id, FakeClock())
    assert report.adopted == [f"audio/{pid}/{tid}/000002.ogg"]
    assert report.torn_journals
    chunks = s.vault.read_manifest()["tracks"][0]["chunks"]
    assert [c["seq"] for c in chunks][:2] == [1, 2]
    assert chunks[1]["start_sample"] == chunks[0]["start_sample"] + chunks[0]["sample_count"]


def test_never_recorded_session_returns_to_draft(chronicle: Chronicle) -> None:
    s = RecordingSession(chronicle, "Pre", FakeControl(), FakeClock())
    s.connected([Speaker("1", "Alice", 11).member])
    s._lock.release()
    report = recover_session(chronicle, s.id, FakeClock())
    assert report.new_state == "draft"
    assert s.vault.read_manifest()["state"] == "draft"


def test_unreadable_manifest_is_rebuilt_from_audit(chronicle: Chronicle) -> None:
    clock = FakeClock()
    s = RecordingSession(chronicle, "Broken", FakeControl(), clock, chunk_seconds=5)
    a = Speaker("1", "Alice", 11)
    s.connected([a.member])
    s.set_consent("1", ConsentState.CONSENTED)
    s.start()
    run(s, clock, 6.0, [a])
    s._lock.release()
    (s.vault.root / "manifest.json").write_text("{not json", encoding="utf-8")
    report = recover_session(chronicle, s.id, FakeClock())
    assert report.previous_state == "unreadable"
    m = s.vault.read_manifest()
    assert m["title"] == "Broken" and m["state"] == "interrupted"
    assert m["participants"][0]["consent"] == "consented"
    assert any("rebuilt from audit" in f for f in m["faults"])


def test_salvage_stops_at_corrupt_page(tmp_path: Path) -> None:
    from historia.capture.ogg import OggOpusStream
    from historia.capture.opus import SILENCE_FRAME

    s = OggOpusStream(1)
    data = s.headers()
    for _ in range(3):
        for _ in range(50):
            s.add(SILENCE_FRAME, 960)
        data += s.take_pages()
    good = salvage_opus(data)
    assert good is not None and good[1] == 150 * 960
    corrupted = bytearray(data)
    third_page = read_pages(data)[4].offset
    corrupted[third_page + 40] ^= 0xFF
    salvaged = salvage_opus(bytes(corrupted))
    assert salvaged is not None and salvaged[1] == 100 * 960
    assert salvage_opus(data[:60]) is None
    assert json.dumps(salvaged[1])  # plain int
