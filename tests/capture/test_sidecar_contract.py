"""Contract tests: the Python supervisor + Discord service against a fake sidecar process.

Guards: token leakage through sidecar logs, recording users the operator did not
consent (adapter-side gate), and a sidecar crash being mistaken for a clean capture.
"""

import logging
import sys
import time
from pathlib import Path

import pytest

from historia.capture.discord import DiscordService
from historia.capture.sidecar import SidecarError
from historia.core.clock import SystemClock
from historia.core.models import ConsentState
from historia.core.state import SessionState
from historia.recording.runner import SessionRunner
from historia.recording.session import RecordingSession
from historia.storage.chronicle import Chronicle

FAKE = str(Path(__file__).resolve().parents[1] / "support" / "fake_sidecar.py")
FAKE_TOKEN = "M" + "a" * 25 + "." + "b" * 6 + "." + "c" * 30


def service(scenario: str = "normal") -> DiscordService:
    return DiscordService(command=[sys.executable, "-u", FAKE, scenario])


@pytest.fixture
def svc():
    s = service()
    yield s
    s.close()


def wait_for(predicate, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_login_identity_and_clock_sync(svc: DiscordService) -> None:
    ident = svc.connect("test-token")
    assert ident.username == "FakeBot"
    assert ident.invite_url.startswith("https://discord.com/oauth2/authorize")
    assert svc.clock is not None
    # Same machine, same QPC clock: the offset is tiny.
    assert abs(svc.clock.offset_ns) < 5_000_000


def test_bad_token_is_rejected_and_process_stopped() -> None:
    s = service()
    with pytest.raises(SidecarError) as err:
        s.connect("wrong")
    assert err.value.code == "auth_failed"
    assert not s.connected


def test_sidecar_stderr_is_redacted(svc: DiscordService, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="historia.capture.sidecar"):
        svc.connect("test-token")
        assert wait_for(lambda: "debug line" in caplog.text)
    assert FAKE_TOKEN not in caplog.text
    assert "[REDACTED]" in caplog.text
    assert "test-token" not in caplog.text


def test_browse_guilds_and_channels(svc: DiscordService) -> None:
    svc.connect("test-token")
    assert [g.name for g in svc.list_guilds()] == ["Table"]
    channels = svc.list_voice_channels("g1")
    assert [(c.name, c.can_connect) for c in channels] == [("Voice", True), ("Locked", False)]
    assert channels[0].members[0].display_name == "Alice"


def test_join_failure_is_reported(svc: DiscordService) -> None:
    svc.connect("test-token")
    with pytest.raises(SidecarError) as err:
        svc.join("g1", "c2")
    assert err.value.code == "join_failed"


def _recording(tmp_path: Path, svc: DiscordService) -> tuple[RecordingSession, SessionRunner]:
    chronicle = Chronicle.create(tmp_path / "c", "C", SystemClock())
    session = RecordingSession(
        chronicle,
        "Contract",
        svc,
        SystemClock(),
        chunk_seconds=2,
        jitter_lag_ms=200,
        capture_info=svc.capture_info(),
    )
    runner = SessionRunner(session, tick_seconds=0.1)
    svc.bind_session(runner.post, session.origin_mono_ns)
    runner.start()
    joined = svc.join("g1", "c1")
    runner.call(
        session.connected,
        list(joined.members),
        guild_id=joined.guild_id,
        guild_name=joined.guild_name,
        channel_id=joined.channel_id,
        channel_name=joined.channel_name,
    )
    return session, runner


def test_full_session_records_only_consented_user(tmp_path: Path, svc: DiscordService) -> None:
    svc.connect("test-token")
    session, runner = _recording(tmp_path, svc)
    runner.call(session.set_consent, "1", ConsentState.CONSENTED)
    runner.call(session.set_consent, "2", ConsentState.EXCLUDED)
    runner.call(session.start)
    time.sleep(2.5)
    state = runner.call(session.stop)
    runner.stop()
    assert state is SessionState.CAPTURED
    m = session.vault.read_manifest()
    assert m["capture"]["adapter"] == "node-sidecar"
    assert m["capture"]["clock_rtt_ns"] > 0
    alice = session.roster.entry("1").participant.id
    tracks = m["tracks"]
    assert [t["participant_id"] for t in tracks] == [alice]
    chunks = tracks[0]["chunks"]
    assert chunks and sum(c["packet_count"] for c in chunks) > 50
    assert m["integrity"]["failed_chunks"] == []
    # Bob was never subscribed, so the fake sidecar never sent his packets.
    bob = session.status().participants[1]
    assert bob.dropped_packets == 0
    assert not (session.vault.root / "audio" / bob.participant_id).exists()


def test_packets_are_placed_near_arrival_time(tmp_path: Path, svc: DiscordService) -> None:
    svc.connect("test-token")
    session, runner = _recording(tmp_path, svc)
    runner.call(session.set_consent, "1", ConsentState.CONSENTED)
    runner.call(session.set_consent, "2", ConsentState.EXCLUDED)
    started = runner.call(session.offset_now)
    runner.call(session.start)
    time.sleep(1.0)
    runner.call(session.stop)
    runner.stop()
    first = session.vault.read_manifest()["tracks"][0]["chunks"][0]
    # The track opens at start; the first chunk begins there (silence-filled if needed).
    assert abs(first["start_offset_ns"] - started) < 200_000_000


def test_sidecar_crash_finalizes_interrupted(tmp_path: Path) -> None:
    svc = service("crash")
    try:
        svc.connect("test-token")
        session, runner = _recording(tmp_path, svc)
        runner.call(session.set_consent, "1", ConsentState.CONSENTED)
        runner.call(session.set_consent, "2", ConsentState.CONSENTED)
        runner.call(session.start)
        assert wait_for(lambda: session.state is SessionState.INTERRUPTED, timeout=10)
        runner.stop()
        m = session.vault.read_manifest()
        assert m["state"] == "interrupted"
        assert m["stop_reason"] == "capture_crash"
        assert all(t["chunks"] for t in m["tracks"])  # what arrived before the crash is kept
    finally:
        svc.close()


def test_late_joiner_arrives_pending(tmp_path: Path) -> None:
    svc = service("late_joiner")
    try:
        svc.connect("test-token")
        session, runner = _recording(tmp_path, svc)
        runner.call(session.set_consent, "1", ConsentState.CONSENTED)
        runner.call(session.set_consent, "2", ConsentState.EXCLUDED)
        runner.call(session.start)
        assert wait_for(lambda: session.roster.get("3") is not None, timeout=5)
        status = runner.status()
        carol = next(p for p in status.participants if p.discord_user_id == "3")
        assert carol.consent is ConsentState.PENDING and not carol.recording
        assert status.state is SessionState.RECORDING
        runner.call(session.stop)
        runner.stop()
    finally:
        svc.close()
