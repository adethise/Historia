"""The real faster-whisper adapter on synthetic speech (opt-in: ``pytest -m slow``).

Downloads Whisper ``tiny`` on first use. Two synthetic voices speak on separate
tracks at known times; each phrase must come back attributed to its own speaker and
placed where it was spoken.
"""

from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.core.models import ConsentState, ns_to_samples
from historia.recording.session import RecordingSession
from historia.storage.chronicle import Chronicle
from historia.transcription.run import transcribe_session
from historia.transcription.whisper import FasterWhisperStt
from tests.support.audio import ogg_packets
from tests.support.fake_capture import FRAME_NS, FakeControl, Speaker, play, run

pytestmark = pytest.mark.slow

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "speech"


@pytest.mark.parametrize("device", ["cpu", "auto"])
def test_tiny_model_transcribes_each_speaker(tmp_path: Path, device: str) -> None:
    clock = FakeClock()
    chronicle = Chronicle.create(tmp_path / "c", "C", clock)
    s = RecordingSession(chronicle, "Speech", FakeControl(), clock, chunk_seconds=5)
    a, b = Speaker("1", "Alice", 11), Speaker("2", "Bob", 22)
    s.connected([a.member, b.member])
    s.set_consent("1", ConsentState.CONSENTED)
    s.set_consent("2", ConsentState.CONSENTED)
    s.start()
    run(s, clock, 1.0)
    a_on = s.offset_now() + FRAME_NS
    play(s, clock, a, ogg_packets(FIXTURES / "a_dragon.ogg"))
    run(s, clock, 1.0)
    b_on = s.offset_now() + FRAME_NS
    play(s, clock, b, ogg_packets(FIXTURES / "b_midnight.ogg"))
    run(s, clock, 1.0)
    s.stop()

    stt = FasterWhisperStt(model="tiny", device=device, language="en")
    report = transcribe_session(chronicle, s.id, stt, FakeClock())
    assert report.status == "completed", report.error

    import json

    segs = [
        json.loads(x)
        for x in (s.vault.root / "stt" / report.run_id / "segments.jsonl").read_text().splitlines()
    ]
    text = {
        name: " ".join(x["text"] for x in segs if x["display_name"] == name).lower()
        for name in ("Alice", "Bob")
    }
    assert "dragon" in text["Alice"] and "mountain" in text["Alice"], text
    assert "midnight" in text["Bob"], text
    assert "dragon" not in text["Bob"] and "midnight" not in text["Alice"]
    first = {
        name: min(x["start_sample"] for x in segs if x["display_name"] == name)
        for name in ("Alice", "Bob")
    }
    # 200 ms of lead-in silence in each fixture; allow Whisper +-0.6 s.
    for name, on in (("Alice", a_on), ("Bob", b_on)):
        assert abs(first[name] - ns_to_samples(on + 200_000_000)) < ns_to_samples(600_000_000)
    meta = json.loads((s.vault.root / "stt" / report.run_id / "run.json").read_text())
    assert meta["stt"]["provider"] == "faster-whisper"
    assert meta["stt"]["model"] == "tiny"
    # Recorded after the run: really the GPU for "auto" (no silent CPU fallback exists).
    assert meta["stt"]["device"] == ("cpu" if device == "cpu" else "cuda")
    assert bool(meta["stt"]["warning"]) == (device == "cpu")
    print(f"\n[{device}] device used: {meta['stt']['device']}")
    print(f"[{device}] Alice: {text['Alice']!r}\n[{device}] Bob: {text['Bob']!r}")
