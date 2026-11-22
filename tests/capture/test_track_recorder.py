"""Guards: losing or misplacing speech across chunk boundaries, overlap, and disk faults.

These tests decode the real Ogg files with ffmpeg (PyAV) and check that speech sits
where it was spoken, within 20 ms, on the session timeline.
"""

import errno
from pathlib import Path

import numpy as np
import pytest

from historia.capture.track_recorder import TrackRecorder, WriteFault
from historia.storage import atomic
from tests.support.audio import FRAME, SR, decode_ogg, encode_tone, loud_regions
from tests.support.sinks import DirSink

TOLERANCE = int(0.020 * SR)


def _play(rec: TrackRecorder, packets: list[bytes], at_sample: int, ssrc: int = 7) -> None:
    """Send packets as a real client would: sequence and RTP keep advancing."""
    for i, p in enumerate(packets):
        seq = (at_sample // FRAME + i) & 0xFFFF
        rec.push(ssrc, seq, 123_456 + at_sample + i * FRAME, at_sample + i * FRAME, p)


def _timeline(sink: DirSink, origin: int, length: int) -> np.ndarray:
    """Reassemble a track on the session timeline from its chunk records."""
    out = np.zeros(length, dtype=np.float32)
    for c in sink.closed:
        audio = decode_ogg(sink.path(c.seq))
        assert len(audio) == c.sample_count, "decoded length must equal recorded length"
        start = c.start_sample - origin
        out[start : start + len(audio)] = audio[: max(0, length - start)]
    return out


def test_silence_rolls_into_fixed_chunks(tmp_path: Path) -> None:
    sink = DirSink(tmp_path)
    rec = TrackRecorder(sink, start_sample=0, chunk_samples=10 * SR)
    rec.advance_to(25 * SR)
    rec.close()
    assert [c.sample_count for c in sink.closed] == [10 * SR, 10 * SR, 5 * SR]
    assert [c.start_sample for c in sink.closed] == [0, 10 * SR, 20 * SR]
    assert all(not p.name.endswith(".partial") for p in tmp_path.iterdir())


def test_bursts_land_at_spoken_offsets_across_chunks(tmp_path: Path) -> None:
    sink = DirSink(tmp_path)
    origin = 5 * SR  # track opened 5 s into the session
    rec = TrackRecorder(sink, start_sample=origin, chunk_samples=10 * SR)
    tone = encode_tone(1.0)
    bursts = [origin + int(2.0 * SR), origin + int(9.5 * SR), origin + int(23.0 * SR)]
    for b in bursts:  # the second burst straddles the 10 s chunk boundary
        _play(rec, tone, b)
    rec.advance_to(origin + 26 * SR)
    rec.close()
    signal = _timeline(sink, origin, 26 * SR)
    found = loud_regions(signal)
    assert len(found) == 3
    for expected, got in zip(bursts, found, strict=True):
        assert abs((expected - origin) - got) <= TOLERANCE


def test_overlapping_speakers_both_preserved(tmp_path: Path) -> None:
    a, b = DirSink(tmp_path / "a"), DirSink(tmp_path / "b")
    ra = TrackRecorder(a, 0, chunk_samples=10 * SR)
    rb = TrackRecorder(b, 0, chunk_samples=10 * SR)
    _play(ra, encode_tone(3.0, 440), 1 * SR)  # A speaks 1-4 s
    _play(rb, encode_tone(3.0, 660), 2 * SR)  # B speaks 2-5 s, overlapping 2-4 s
    for r in (ra, rb):
        r.advance_to(6 * SR)
        r.close()
    sa, sb = _timeline(a, 0, 6 * SR), _timeline(b, 0, 6 * SR)
    window = slice(int(2.5 * SR), int(3.5 * SR))
    assert np.sqrt((sa[window] ** 2).mean()) > 0.1
    assert np.sqrt((sb[window] ** 2).mean()) > 0.1


def test_disk_fault_raises_and_keeps_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = DirSink(tmp_path)
    rec = TrackRecorder(sink, 0, chunk_samples=30 * SR, page_packets=10)
    _play(rec, encode_tone(0.5), 0)  # 25 packets: two fsynced pages
    durable = (tmp_path / "000001.ogg.partial").stat().st_size

    def full(fd: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(atomic.os, "fsync", full)
    with pytest.raises(WriteFault):
        _play(rec, encode_tone(0.5), SR)
    assert rec.failed
    assert (tmp_path / "000001.ogg.partial").stat().st_size >= durable
    with pytest.raises(WriteFault):
        rec.advance_to(5 * SR)


def test_close_without_audio_creates_no_file(tmp_path: Path) -> None:
    sink = DirSink(tmp_path)
    rec = TrackRecorder(sink, 0)
    rec.close()
    assert sink.closed == []
    assert list(tmp_path.iterdir()) == []
