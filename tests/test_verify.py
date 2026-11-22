"""The gate-test evidence report. Guards: the report passing a session that violates
a gate (unconsented audio, a damaged chunk) or missing overlap/reconnect evidence."""

from pathlib import Path

from historia import cli
from historia.capture.port import MemberJoined, MemberLeft
from historia.core.clock import FakeClock
from historia.core.models import ConsentState
from historia.recording.session import RecordingSession
from historia.storage.chronicle import Chronicle
from historia.verify import verify_session
from tests.support.fake_capture import FRAME_NS, FakeControl, Speaker, run


def _gate_like_session(tmp_path: Path):
    clock = FakeClock()
    chronicle = Chronicle.create(tmp_path / "c", "C", clock)
    s = RecordingSession(chronicle, "Gate", FakeControl(), clock, chunk_seconds=5)
    a, b, x = Speaker("1", "Alice", 11, 440), Speaker("2", "Bob", 22, 660), Speaker("3", "Xan", 33)
    s.connected([a.member, b.member, x.member])
    s.set_consent("1", ConsentState.CONSENTED)
    s.set_consent("2", ConsentState.CONSENTED)
    s.set_consent("3", ConsentState.EXCLUDED)
    s.start()
    run(s, clock, 1.0)
    a_on = s.offset_now() + FRAME_NS
    run(s, clock, 2.0, [a, x])
    run(s, clock, 2.0, [a, b, x])  # 2 s overlap; Xan talks but is excluded
    s.handle(MemberLeft("2", s.offset_now()))
    run(s, clock, 1.0, [a])
    b.reconnect()
    s.handle(MemberJoined(b.member, s.offset_now()))
    run(s, clock, 2.0, [b])
    run(s, clock, 0.5)
    s.stop()
    return chronicle, s, a_on


def test_report_passes_good_session_with_overlap_and_reconnect(tmp_path: Path) -> None:
    _, s, a_on = _gate_like_session(tmp_path)
    r = verify_session(s.vault)
    assert r.ok, [c for c in r.checks if not c.ok]
    by = {p.display_name: p for p in r.participants}
    assert by["Bob"].intervals == 2 and by["Bob"].tracks == 2
    assert by["Xan"].tracks == 0 and not by["Xan"].problems
    assert 1.8 <= r.overlaps_s["Alice + Bob"] <= 2.2
    rec0 = s.vault.read_manifest()["recording_started_offset_ns"]
    assert abs(by["Alice"].onsets_s[0] - (a_on - rec0) / 1e9) < 0.05
    assert len(by["Bob"].onsets_s) == 2


def test_report_fails_on_damaged_chunk_and_unconsented_audio(tmp_path: Path) -> None:
    _, s, _ = _gate_like_session(tmp_path)
    chunk = sorted(s.vault.root.glob("audio/**/*.ogg"))[0]
    data = bytearray(chunk.read_bytes())
    data[-1] ^= 0xFF
    chunk.write_bytes(bytes(data))
    xan = s.roster.entry("3").participant.id
    (s.vault.root / "audio" / xan).mkdir()
    r = verify_session(s.vault)
    failed = {c.name for c in r.checks if not c.ok}
    assert "every chunk matches its checksum" in failed
    assert "no audio for anyone who never consented" in failed
    assert not r.ok


def test_cli_verify_defaults_to_latest_session(tmp_path: Path, capsys) -> None:
    chronicle, _, _ = _gate_like_session(tmp_path)
    out = tmp_path / "evidence.json"
    assert cli.main(["verify", "--chronicle", str(chronicle.root), "--json", str(out)]) == 0
    text = capsys.readouterr().out
    assert "RESULT: PASS" in text and "Alice + Bob" in text
    assert '"ok": true' in out.read_text(encoding="utf-8")
