"""Live end-to-end capture through real Discord (opt-in: ``uv run pytest -m live``).

Needs the test setup in .env (see scripts/check_discord_setup.py). Two emitter bots
play known tones; the full Python stack (DiscordService -> SessionRunner ->
RecordingSession -> vault) records them. Mirrors exit gates 1-4 and 6 with bots.

Anyone else present in the test channel is excluded and never recorded.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from historia.capture.discord import SIDECAR_DIR, DiscordService
from historia.capture.ogg import OggOpusStream
from historia.capture.port import Member
from historia.core.clock import SystemClock
from historia.core.models import ConsentState, ns_to_samples
from historia.core.state import SessionState
from historia.recording.runner import SessionRunner
from historia.recording.session import RecordingSession
from historia.storage.chronicle import Chronicle
from tests.support.audio import decode_ogg, encode_tone, loud_regions

pytestmark = pytest.mark.live

REPO = Path(__file__).resolve().parents[2]
KEYS = (
    "HISTORIA_TEST_RECORDER_TOKEN",
    "HISTORIA_TEST_EMITTER_A_TOKEN",
    "HISTORIA_TEST_EMITTER_B_TOKEN",
    "HISTORIA_TEST_GUILD_ID",
    "HISTORIA_TEST_CHANNEL_ID",
)


def load_env() -> dict[str, str]:
    import os

    env: dict[str, str] = {}
    path = REPO / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip().strip("'\"")
    env.update({k: v for k, v in os.environ.items() if k.startswith("HISTORIA_TEST_")})
    return env


ENV = load_env()
if not all(ENV.get(k) for k in KEYS) or shutil.which("node") is None:
    pytest.skip("live Discord test setup not configured", allow_module_level=True)


def write_tones(directory: Path) -> None:
    for name, freq, secs in (("a_440_3s.ogg", 440, 3.0), ("b_660_3s.ogg", 660, 3.0)):
        s = OggOpusStream(serial=freq)
        data = s.headers()
        for p in encode_tone(secs, freq):
            s.add(p, 960)
        (directory / name).write_bytes(data + s.take_pages(eos=True))


class Emitters:
    def __init__(self, tones: Path):
        self.proc = subprocess.Popen(  # noqa: S603
            [shutil.which("node"), str(SIDECAR_DIR / "spike" / "emit.mjs"), str(tones)],
            cwd=SIDECAR_DIR,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self.events: list[dict] = []
        self.ready = threading.Event()
        self.done = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            msg = json.loads(line)
            self.events.append(msg)
            if msg["type"] == "ready":
                self.ready.set()
            if msg["type"] == "done":
                self.done.set()
        self.done.set()

    @property
    def ids(self) -> dict[str, str]:
        return next(e["ids"] for e in self.events if e["type"] == "ready")

    def go(self) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write("go\n")
        self.proc.stdin.flush()

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()


def signal_for(session: RecordingSession, user_id: str, length_ns: int) -> np.ndarray:
    pid = session.roster.entry(user_id).participant.id
    out = np.zeros(ns_to_samples(length_ns), dtype=np.float32)
    for t in session.manifest(include_chunks=True)["tracks"]:
        if t["participant_id"] != pid:
            continue
        for c in t["chunks"]:
            audio = decode_ogg(session.vault.root / c["path"])
            assert len(audio) == c["sample_count"]
            s = c["start_sample"]
            e = min(len(out), s + len(audio))
            out[s:e] = audio[: e - s]
    return out


def test_live_two_emitters_overlap_and_reconnect(tmp_path: Path) -> None:
    tones = tmp_path / "tones"
    tones.mkdir()
    write_tones(tones)
    emitters = Emitters(tones)
    svc = DiscordService()
    try:
        assert emitters.ready.wait(60), "emitter bots did not join"
        ids = emitters.ids
        svc.connect(ENV["HISTORIA_TEST_RECORDER_TOKEN"])
        chronicle = Chronicle.create(tmp_path / "chronicle", "Live", SystemClock())
        session = RecordingSession(
            chronicle, "Live gate", svc, SystemClock(), capture_info=svc.capture_info()
        )
        runner = SessionRunner(session)
        svc.bind_session(runner.post, session.origin_mono_ns)
        runner.start()
        joined = svc.join(ENV["HISTORIA_TEST_GUILD_ID"], ENV["HISTORIA_TEST_CHANNEL_ID"])
        # The emitters stand in for people. The engine excludes bot accounts on
        # sight, so present them as ordinary members; every other bot stays excluded.
        members = [
            Member(m.user_id, m.display_name, is_bot=False) if m.user_id in ids.values() else m
            for m in joined.members
        ]
        runner.call(
            session.connected,
            members,
            guild_id=joined.guild_id,
            channel_id=joined.channel_id,
            channel_name=joined.channel_name,
        )
        for m in members:
            if m.is_bot:
                continue
            consent = ConsentState.CONSENTED if m.user_id in ids.values() else ConsentState.EXCLUDED
            runner.call(session.set_consent, m.user_id, consent)
        assert session.can_start
        runner.call(session.start)
        emitters.go()
        assert emitters.done.wait(60), "emitter schedule did not finish"
        time.sleep(1.5)
        end = runner.call(session.offset_now)
        assert runner.call(session.stop) is SessionState.CAPTURED
        runner.stop()

        m = session.vault.read_manifest()
        assert m["integrity"]["failed_chunks"] == []
        by_user = {p["discord_user_id"]: p for p in m["participants"]}
        assert by_user[ids["A"]]["decrypt_failures"] == 0
        assert by_user[ids["B"]]["decrypt_failures"] == 0
        # Reconnect: B has two participation intervals and two tracks.
        assert [i["connection_instance"] for i in by_user[ids["B"]]["intervals"]] == [1, 2]
        b_tracks = [t for t in m["tracks"] if t["participant_id"] == by_user[ids["B"]]["id"]]
        assert len(b_tracks) == 2

        assert svc.clock is not None
        plays = [e for e in emitters.events if e["type"] == "emitter_playing"]
        signals = {w: signal_for(session, ids[w], end) for w in ("A", "B")}
        found = {w: loud_regions(signals[w]) for w in ("A", "B")}
        assert len(found["A"]) == 1 and len(found["B"]) == 2, found
        cursor = {"A": 0, "B": 0}
        for play in plays:
            who = play["who"]
            expected = ns_to_samples(svc.clock.to_local(int(play["t_ns"])) - session.origin_mono_ns)
            got = found[who][cursor[who]]
            cursor[who] += 1
            latency_ms = (got - expected) / 48
            assert 0 <= latency_ms <= 250, f"{who} burst landed {latency_ms:.0f} ms after play"
        # Overlap: A (0.5-3.5 s) and B (2.0-5.0 s) both loud in between.
        b0 = found["B"][0]
        window = slice(b0 + 9_600, b0 + 48_000)
        for w in ("A", "B"):
            assert np.sqrt((signals[w][window] ** 2).mean()) > 0.1, f"overlap lost on {w}"
    finally:
        emitters.close()
        svc.close()
