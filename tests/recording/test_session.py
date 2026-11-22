"""Recording engine scenarios against a fake capture adapter.

Mirrors vision.md MVP acceptance scenarios 1 (consent gate), 3 (reconnect), and
5 (failure -> interrupted, chunks playable), plus withdrawal, late joiners, and the
Phase 1 exit gates that do not need real Discord.
"""

import errno
from pathlib import Path

import numpy as np
import pytest

from historia.capture.port import ConnectionLost, Member, MemberJoined, MemberLeft
from historia.core.clock import FakeClock
from historia.core.models import ConsentState, ns_to_samples
from historia.core.state import SessionState
from historia.recording.session import RecordingSession, SessionError
from historia.storage import atomic
from historia.storage.chronicle import Chronicle
from tests.support.audio import decode_ogg, loud_regions
from tests.support.fake_capture import FRAME_NS, FakeControl, Speaker, run

C = ConsentState
S = SessionState
TOLERANCE = 960  # 20 ms, the plan's alignment bound


def _first_packet(offset_ns: int) -> int:
    """``run`` advances the clock one 20 ms frame before sending each packet."""
    return ns_to_samples(offset_ns + FRAME_NS)


@pytest.fixture
def env(tmp_path: Path):
    clock = FakeClock()
    chronicle = Chronicle.create(tmp_path / "chronicle", "Test Chronicle", clock)
    control = FakeControl()
    return chronicle, control, clock


def _session(env, **kw) -> RecordingSession:
    chronicle, control, clock = env
    return RecordingSession(chronicle, "Session 1", control, clock, chunk_seconds=5, **kw)


def _audio_files(session: RecordingSession) -> list[Path]:
    return sorted(session.vault.root.glob("audio/**/*.ogg"))


def _events(session: RecordingSession) -> list[str]:
    return [r["event"] for r in session.vault.read_audit().records]


def _chunks_for(session: RecordingSession, user_id: str) -> list[dict]:
    pid = session.roster.entry(user_id).participant.id
    out = []
    for t in session.manifest(include_chunks=True)["tracks"]:
        if t["participant_id"] == pid:
            out.extend(t["chunks"])
    return out


def _signal(session: RecordingSession, user_id: str, length_ns: int) -> np.ndarray:
    """Reassemble one participant's audio on the session timeline."""
    out = np.zeros(ns_to_samples(length_ns), dtype=np.float32)
    for c in _chunks_for(session, user_id):
        audio = decode_ogg(session.vault.root / c["path"])
        start = c["start_sample"]
        end = min(len(out), start + len(audio))
        out[start:end] = audio[: end - start]
    return out


# -- creation and consent gate --------------------------------------------------------


def test_session_requires_a_name(env) -> None:
    chronicle, control, clock = env
    with pytest.raises(SessionError):
        RecordingSession(chronicle, "   ", control, clock)


def test_new_session_is_durable_draft(env) -> None:
    s = _session(env)
    m = s.vault.read_manifest()
    assert m["state"] == "draft"
    assert m["title"] == "Session 1"
    assert _events(s) == ["session_created"]


def test_cannot_start_until_every_participant_decided(env) -> None:
    a, b = Speaker("1", "Alice", 11), Speaker("2", "Bob", 22)
    s = _session(env)
    s.connected([a.member, b.member])
    assert s.state is S.CONNECTED
    with pytest.raises(SessionError):
        s.start()
    s.set_consent("1", C.CONSENTED)
    assert not s.can_start
    s.set_consent("2", C.EXCLUDED)
    assert s.state is S.READY
    s.start()
    assert s.state is S.RECORDING


def test_excluded_participant_produces_no_audio_and_is_never_subscribed(env) -> None:
    """Acceptance scenario 1."""
    chronicle, control, clock = env
    a, b = Speaker("1", "Alice", 11), Speaker("2", "Bob", 22, 660)
    s = _session(env)
    s.connected([a.member, b.member])
    s.set_consent("1", C.CONSENTED)
    s.set_consent("2", C.EXCLUDED)
    s.start()
    run(s, clock, 3.0, [a, b])  # Bob's packets arrive anyway
    assert s.stop() is S.CAPTURED
    assert "2" not in {u for op, u in control.calls if op == "subscribe"}
    bob_pid = s.roster.entry("2").participant.id
    assert not (s.vault.root / "audio" / bob_pid).exists()
    assert s.status().participants[1].dropped_packets == 150
    assert s.status().participants[1].ignored_packets == 0
    assert "unconsented_audio_dropped" in _events(s)


def test_consenting_speaker_after_stop_is_not_reported_as_unconsented(env) -> None:
    """Real session 2026-11-21: someone still talking as Stop was pressed showed
    "audio ignored (no consent)" although everyone had consented."""
    chronicle, control, clock = env
    a = Speaker("1", "Alice", 11)
    s = _session(env)
    s.connected([a.member])
    s.set_consent("1", C.CONSENTED)
    s.start()
    run(s, clock, 1.0, [a])
    assert s.stop() is S.CAPTURED
    audit_before = s.vault.read_audit().records
    run(s, clock, 1.0, [a])  # packets still in flight after Stop
    alice = s.status().participants[0]
    assert alice.dropped_packets == 0
    assert alice.ignored_packets == 50
    assert s.vault.read_audit().records == audit_before  # audit closed once final
    assert s.manifest()["participants"][0]["dropped_unconsented_packets"] == 0


def test_consenting_speaker_before_start_is_ignored_not_unconsented(env) -> None:
    chronicle, control, clock = env
    a = Speaker("1", "Alice", 11)
    s = _session(env)
    s.connected([a.member])
    s.set_consent("1", C.CONSENTED)
    assert s.state is S.READY
    run(s, clock, 1.0, [a])  # talking while the group gets ready
    s.start()
    s.stop()
    assert _events(s).count("audio_ignored_outside_recording") == 1
    assert "unconsented_audio_dropped" not in _events(s)
    record = next(
        r for r in s.vault.read_audit().records if r["event"] == "audio_ignored_outside_recording"
    )
    assert record["session_state"] == "ready"
    m = s.manifest()["participants"][0]
    assert (m["dropped_unconsented_packets"], m["ignored_outside_recording_packets"]) == (0, 50)


def test_bot_accounts_are_excluded_automatically(env) -> None:
    s = _session(env)
    s.connected([Member("9", "MusicBot", is_bot=True), Member("1", "Alice")])
    assert s.roster.entry("9").consent is C.EXCLUDED
    with pytest.raises(SessionError):
        s.set_consent("9", C.CONSENTED)


def test_new_pending_joiner_before_start_unreadies_session(env) -> None:
    s = _session(env)
    s.connected([Member("1", "Alice")])
    s.set_consent("1", C.CONSENTED)
    assert s.state is S.READY
    s.handle(MemberJoined(Member("2", "Bob"), s.offset_now()))
    assert s.state is S.CONNECTED
    assert not s.can_start


# -- late joiners and withdrawal ---------------------------------------------------------


def test_late_joiner_is_unrecorded_until_consent(env) -> None:
    chronicle, control, clock = env
    a, b = Speaker("1", "Alice", 11), Speaker("2", "Bob", 22, 660)
    s = _session(env)
    s.connected([a.member])
    s.set_consent("1", C.CONSENTED)
    s.start()
    run(s, clock, 1.0, [a])
    s.handle(MemberJoined(b.member, s.offset_now()))
    assert s.state is S.RECORDING  # others keep recording
    run(s, clock, 2.0, [a, b])  # Bob talks before consent: dropped
    assert _chunks_for(s, "2") == []
    consent_at = s.offset_now()
    s.set_consent("2", C.CONSENTED)
    run(s, clock, 2.0, [a, b])
    s.stop()
    bob = _signal(s, "2", s.offset_now())
    onsets = loud_regions(bob)
    assert len(onsets) == 1
    assert abs(onsets[0] - _first_packet(consent_at)) <= TOLERANCE
    assert "late_joiner_pending" in _events(s)


def test_withdrawal_closes_track_and_stops_storage(env) -> None:
    chronicle, control, clock = env
    a = Speaker("1", "Alice", 11)
    s = _session(env)
    s.connected([a.member])
    s.set_consent("1", C.CONSENTED)
    s.start()
    run(s, clock, 2.0, [a])
    s.set_consent("1", C.EXCLUDED, note="asked to stop")
    assert s.roster.entry("1").consent is C.WITHDRAWN
    assert ("unsubscribe", "1") in control.calls
    files_before = _audio_files(s)
    run(s, clock, 3.0, [a])
    assert _audio_files(s) == files_before
    track = s.manifest()["tracks"][0]
    assert track["close_reason"] == "consent_withdrawn"
    s.stop()
    history = s.vault.read_manifest()["participants"][0]["consent_history"]
    assert [h["state"] for h in history] == ["consented", "withdrawn"]
    assert history[1]["note"] == "asked to stop"


# -- reconnect ------------------------------------------------------------------------


def test_leave_and_rejoin_creates_new_intervals_without_overwrite(env) -> None:
    """Acceptance scenario 3."""
    chronicle, control, clock = env
    a = Speaker("1", "Alice", 11)
    s = _session(env)
    s.connected([a.member])
    s.set_consent("1", C.CONSENTED)
    s.start()
    run(s, clock, 6.0, [a])
    s.handle(MemberLeft("1", s.offset_now()))
    first_files = {p: p.read_bytes() for p in _audio_files(s)}
    assert first_files
    run(s, clock, 2.0)
    a.reconnect()
    s.handle(MemberJoined(a.member, s.offset_now()))
    run(s, clock, 3.0, [a])
    assert s.stop() is S.CAPTURED
    for p, data in first_files.items():
        assert p.read_bytes() == data
    m = s.vault.read_manifest()
    intervals = m["participants"][0]["intervals"]
    assert [i["connection_instance"] for i in intervals] == [1, 2]
    assert intervals[0]["left_offset_ns"] is not None
    assert len(m["tracks"]) == 2
    assert m["tracks"][0]["participation_interval_id"] == intervals[0]["id"]
    assert m["tracks"][1]["participation_interval_id"] == intervals[1]["id"]
    assert m["tracks"][0]["close_reason"] == "participant_left"


# -- alignment and overlap --------------------------------------------------------------


def test_two_speakers_align_on_session_timeline_with_overlap(env) -> None:
    """Exit gates 1-3: separate playable files, overlap kept, timestamps align."""
    chronicle, control, clock = env
    a, b = Speaker("1", "Alice", 11, 440), Speaker("2", "Bob", 22, 660)
    s = _session(env)
    s.connected([a.member, b.member])
    s.set_consent("1", C.CONSENTED)
    s.set_consent("2", C.CONSENTED)
    s.start()
    run(s, clock, 1.0)
    a_on = s.offset_now()
    run(s, clock, 2.0, [a])
    b_on = s.offset_now()
    run(s, clock, 3.0, [a, b])  # overlap
    run(s, clock, 6.0, [b])  # crosses chunk boundaries
    run(s, clock, 1.0)
    end = s.offset_now()
    assert s.stop() is S.CAPTURED
    sa, sb = _signal(s, "1", end), _signal(s, "2", end)
    assert abs(loud_regions(sa)[0] - _first_packet(a_on)) <= TOLERANCE
    assert abs(loud_regions(sb)[0] - _first_packet(b_on)) <= TOLERANCE
    overlap = slice(ns_to_samples(b_on) + 4800, ns_to_samples(b_on) + 48_000)
    assert np.sqrt((sa[overlap] ** 2).mean()) > 0.1
    assert np.sqrt((sb[overlap] ** 2).mean()) > 0.1
    a_paths = {c["path"] for c in _chunks_for(s, "1")}
    b_paths = {c["path"] for c in _chunks_for(s, "2")}
    assert a_paths and b_paths and not (a_paths & b_paths)


# -- finalization paths --------------------------------------------------------------------


def test_operator_stop_produces_complete_manifest(env) -> None:
    """Exit gate 6."""
    chronicle, control, clock = env
    a = Speaker("1", "Alice", 11)
    s = _session(env)
    s.connected([a.member], guild_id="g", channel_id="c", channel_name="Table")
    s.set_consent("1", C.CONSENTED)
    s.start()
    run(s, clock, 12.0, [a])
    assert s.stop() is S.CAPTURED
    assert control.disconnected
    m = s.vault.read_manifest()
    assert m["state"] == "captured"
    assert m["stop_reason"] == "operator"
    chunks = m["tracks"][0]["chunks"]
    assert len(chunks) == 3
    assert m["integrity"] == {"verified_chunks": 3, "failed_chunks": []}
    assert (
        sum(c["sample_count"] for c in chunks)
        == m["tracks"][0]["end_sample"] - m["tracks"][0]["start_sample"]
    )
    assert _events(s)[-1] == "session_finalized"


def test_bot_disconnect_is_interrupted_and_chunks_playable(env) -> None:
    """Acceptance scenario 5 (connection failure)."""
    chronicle, control, clock = env
    a = Speaker("1", "Alice", 11)
    s = _session(env)
    s.connected([a.member])
    s.set_consent("1", C.CONSENTED)
    s.start()
    run(s, clock, 7.0, [a])
    s.handle(ConnectionLost(s.offset_now(), "voice websocket closed"))
    assert s.state is S.INTERRUPTED
    m = s.vault.read_manifest()
    assert m["stop_reason"] == "bot_disconnect"
    for c in m["tracks"][0]["chunks"]:
        assert len(decode_ogg(s.vault.root / c["path"])) == c["sample_count"]


def test_shutdown_finalizes_as_captured(env) -> None:
    chronicle, control, clock = env
    a = Speaker("1", "Alice", 11)
    s = _session(env)
    s.connected([a.member])
    s.set_consent("1", C.CONSENTED)
    s.start()
    run(s, clock, 2.0, [a])
    assert s.shutdown() is S.CAPTURED
    assert s.vault.read_manifest()["stop_reason"] == "shutdown"


def test_disk_full_finalizes_interrupted_and_keeps_completed_chunks(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance scenario 5 (write failure)."""
    chronicle, control, clock = env
    a = Speaker("1", "Alice", 11)
    s = _session(env)
    s.connected([a.member])
    s.set_consent("1", C.CONSENTED)
    s.start()
    run(s, clock, 6.0, [a])  # one committed 5 s chunk, one open
    committed = _chunks_for(s, "1")
    assert len(committed) == 1

    def full(fd: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    real_fsync = atomic.os.fsync
    monkeypatch.setattr(atomic.os, "fsync", full)
    run(s, clock, 2.0, [a])
    monkeypatch.setattr(atomic.os, "fsync", real_fsync)
    assert s.state is S.INTERRUPTED
    assert s.vault.verify_chunk(committed[0])
    assert s.vault.partial_chunk_files()  # the open chunk is left for recovery
    assert any("write fault" in f for f in s.status().faults)
    # With every fsync failing the manifest cannot move past "recording" on disk.
    # That is honest: startup recovery (increment 8) resolves non-terminal sessions.
    assert s.vault.read_manifest()["state"] in {"recording", "finalizing"}


def test_transient_fault_finalizes_interrupted_on_disk(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A single failed fsync stops the session; later writes succeed and say so."""
    chronicle, control, clock = env
    a = Speaker("1", "Alice", 11)
    s = _session(env)
    s.connected([a.member])
    s.set_consent("1", C.CONSENTED)
    s.start()
    run(s, clock, 2.0, [a])
    real_fsync = atomic.os.fsync
    calls = {"n": 0}

    def flaky(fd: int) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError(errno.EIO, "I/O error")
        real_fsync(fd)

    monkeypatch.setattr(atomic.os, "fsync", flaky)
    run(s, clock, 2.0, [a])
    assert s.state is S.INTERRUPTED
    m = s.vault.read_manifest()
    assert m["state"] == "interrupted"
    assert m["stop_reason"] == "write_fault"
    assert m["tracks"][0]["close_reason"] == "write_fault"


def test_stop_before_recording_returns_to_draft(env) -> None:
    chronicle, control, clock = env
    s = _session(env)
    s.connected([Member("1", "Alice")])
    assert s.stop() is S.DRAFT
    assert control.disconnected
    assert _audio_files(s) == []


def test_consent_is_frozen_after_capture(env) -> None:
    s = _session(env)
    s.connected([Member("1", "Alice")])
    s.set_consent("1", C.CONSENTED)
    s.start()
    s.stop()
    with pytest.raises(SessionError):
        s.set_consent("1", C.EXCLUDED)
