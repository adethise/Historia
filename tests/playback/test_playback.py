"""Span playback from source chunks (ADR 0011).

Guards: playing the wrong part of a track (a reviewer would then "confirm" text
or a speaker against the wrong audio), gaps or drop-outs at chunk boundaries,
and a missing audio device crashing review.
"""

import numpy as np
import pytest

from historia.core.models import SAMPLE_RATE, ns_to_samples
from historia.playback.decode import mix
from historia.playback.player import Player
from historia.playback.port import FakeOutput, PlaybackUnavailable
from historia.playback.sd_output import _resample
from tests.transcription.test_run import _captured_session

FRAME = SAMPLE_RATE // 50  # 20 ms


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    chronicle, s, marks = _captured_session(tmp_path_factory.mktemp("play"), chunk_seconds=1)
    m = s.vault.read_manifest()
    tracks = {
        t["id"]: s.vault.read_chunks(t["participant_id"], t["id"]).records for t in m["tracks"]
    }
    by_name = {
        p["display_name"]: next(t["id"] for t in m["tracks"] if t["participant_id"] == p["id"])
        for p in m["participants"]
    }
    return s.vault.root, tracks, by_name, marks


def _rms(x: np.ndarray) -> np.ndarray:
    n = len(x) // FRAME
    return np.sqrt((x[: n * FRAME].reshape(n, FRAME) ** 2).mean(axis=1))


def _peak_hz(x: np.ndarray) -> set[int]:
    spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    freqs = np.fft.rfftfreq(len(x), 1 / SAMPLE_RATE)
    strong = spectrum > spectrum.max() * 0.25
    return {int(round(f / 10) * 10) for f in freqs[strong]}


def test_onset_lands_where_it_was_spoken(recorded) -> None:
    root, tracks, by_name, marks = recorded
    out = FakeOutput()
    player = Player(out, root, tracks)
    a_on = marks["a_on"]
    playing = player.play(a_on, a_on + 1_000_000_000, track_id=by_name["Alice"], pad_ns=500_000_000)
    samples, rate = out.played[-1]
    assert rate == SAMPLE_RATE and playing.track_ids == (by_name["Alice"],)
    assert len(samples) == playing.end_sample - playing.start_sample
    loud = np.nonzero(_rms(samples) > 0.05)[0]
    onset = playing.start_sample + loud[0] * FRAME
    assert abs(onset - ns_to_samples(a_on)) <= ns_to_samples(30_000_000)


def test_no_dropout_across_chunk_boundaries(recorded) -> None:
    root, tracks, by_name, marks = recorded
    out = FakeOutput()
    alice = by_name["Alice"]
    # Alice speaks for 4 s from a_on; 1 s chunks, so this crosses several boundaries.
    start, end = marks["a_on"] + 100_000_000, marks["a_on"] + 3_900_000_000
    boundaries = [c["start_sample"] for c in tracks[alice]]
    assert any(ns_to_samples(start) < b < ns_to_samples(end) for b in boundaries)
    Player(out, root, tracks).play(start, end, track_id=alice, pad_ns=0)
    assert (_rms(out.played[-1][0]) > 0.05).all()


def test_mixed_span_contains_every_speaker_solo_contains_one(recorded) -> None:
    root, tracks, by_name, marks = recorded
    out = FakeOutput()
    player = Player(out, root, tracks)
    start, end = marks["b_on"] + 200_000_000, marks["b_on"] + 1_200_000_000  # overlap
    player.play(start, end, pad_ns=0)
    mixed = out.played[-1][0]
    assert {440, 660} <= _peak_hz(mixed)
    assert np.abs(mixed).max() <= 0.98 + 1e-6
    player.play(start, end, track_id=by_name["Alice"], pad_ns=0)
    assert 660 not in _peak_hz(out.played[-1][0])


def test_position_maps_back_to_the_timeline(recorded) -> None:
    root, tracks, by_name, marks = recorded
    out = FakeOutput()
    player = Player(out, root, tracks)
    playing = player.play(marks["a_on"], marks["a_on"] + 10**9, track_id=by_name["Alice"])
    out.position = 0.5
    assert player.position_ns() == playing.offset_ns_at(0.5)
    out.finish()
    assert player.position_ns() is None and player.current is None


def test_missing_device_is_a_visible_error_not_a_crash(recorded) -> None:
    root, tracks, by_name, marks = recorded
    with pytest.raises(PlaybackUnavailable, match="no audio output"):
        Player(None, root, tracks).play(0, 10**9)
    with pytest.raises(PlaybackUnavailable, match="device gone"):
        Player(FakeOutput(fail="device gone"), root, tracks).play(marks["a_on"], marks["a_on"] + 1)


def test_mix_scales_only_when_clipping_and_resample_keeps_duration() -> None:
    quiet = [np.full(10, 0.2, np.float32), np.full(10, 0.3, np.float32)]
    assert np.allclose(mix(quiet), 0.5)
    loud = mix([np.full(10, 0.8, np.float32), np.full(10, 0.8, np.float32)])
    assert np.isclose(np.abs(loud).max(), 0.98)
    x = np.sin(np.linspace(0, 100, 48_000)).astype(np.float32)
    assert len(_resample(x, 48_000, 44_100)) == 44_100


@pytest.mark.slow
def test_real_output_device_plays_a_short_tone() -> None:  # pragma: no cover - hardware
    from historia.playback.sd_output import SoundDeviceOutput

    out = SoundDeviceOutput()
    tone = (0.05 * np.sin(np.arange(4800) * 2 * np.pi * 440 / 48_000)).astype(np.float32)
    out.play(tone, 48_000)
    assert out.position_s() is not None
    out.stop()
    assert out.position_s() is None
