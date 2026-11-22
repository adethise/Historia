"""Guards: tracks drifting apart during silence, and real speech being discarded."""

from historia.capture.opus import SILENCE_FRAME
from historia.capture.timeline import TrackTimeline

VOICE = bytes([(31 << 3) | 0x04, 1, 2, 3])  # CELT 20 ms stereo, arbitrary payload


class Log:
    def __init__(self) -> None:
        self.frames: list[tuple[bytes, int, bool]] = []

    def __call__(self, data: bytes, samples: int, silence: bool) -> None:
        self.frames.append((data, samples, silence))

    def voice_positions(self, start: int) -> list[int]:
        pos, out = start, []
        for _data, samples, silence in self.frames:
            if not silence:
                out.append(pos)
            pos += samples
        return out


def test_first_packet_placed_by_arrival_after_silence() -> None:
    log = Log()
    tl = TrackTimeline(0, log)
    tl.push(ssrc=1, seq=10, rtp_ts=5000, arrival_sample=48_000, data=VOICE)
    assert log.voice_positions(0) == [48_000]
    assert tl.stats["silence_frames"] == 50


def test_burst_follows_rtp_not_jittery_arrival() -> None:
    log = Log()
    tl = TrackTimeline(0, log)
    arrivals = [9600, 10_560 + 300, 11_520 - 200, 12_480 + 900]  # jitter up to ~19 ms
    for i, arr in enumerate(arrivals):
        tl.push(1, 100 + i, 1000 + 960 * i, arr, VOICE)
    assert log.voice_positions(0) == [9600, 10_560, 11_520, 12_480]


def test_rtp_gap_inside_burst_becomes_silence() -> None:
    log = Log()
    tl = TrackTimeline(0, log)
    tl.push(1, 1, 0, 0, VOICE)
    tl.push(1, 2, 960 * 11, 960 * 11, VOICE)  # 200 ms gap where RTP did advance
    assert log.voice_positions(0) == [0, 960 * 11]


def test_duplicates_and_older_packets_are_dropped_and_counted() -> None:
    log = Log()
    tl = TrackTimeline(0, log)
    tl.push(1, 5, 0, 0, VOICE)
    tl.push(1, 5, 0, 0, VOICE)
    tl.push(1, 4, 0, 0, VOICE)
    assert len(log.voice_positions(0)) == 1
    assert tl.stats["dropped_duplicate_or_old"] == 2


def test_sequence_restart_far_behind_is_kept_as_new_burst() -> None:
    log = Log()
    tl = TrackTimeline(0, log)
    tl.push(1, 5000, 0, 0, VOICE)
    tl.push(1, 3, 77, 48_000, VOICE)  # sender restarted its counter
    assert log.voice_positions(0) == [0, 48_000]
    assert tl.stats["seq_restarts"] == 1
    assert tl.stats["dropped_duplicate_or_old"] == 0


def test_sequence_wraparound_is_not_mistaken_for_old() -> None:
    log = Log()
    tl = TrackTimeline(0, log)
    tl.push(1, 0xFFFF, 0xFFFFFC40, 0, VOICE)
    tl.push(1, 0x0000, 0x00000000, 960, VOICE)  # both seq and RTP wrap
    assert log.voice_positions(0) == [0, 960]


def test_late_packet_is_shifted_not_dropped() -> None:
    log = Log()
    tl = TrackTimeline(0, log)
    tl.advance_to(48_000)  # silence already written up to 1 s
    tl.push(1, 1, 0, 24_000, VOICE)  # arrived for 0.5 s, slot is gone
    assert log.voice_positions(0) == [48_000]
    assert tl.stats["shifted_packets"] == 1
    assert tl.stats["shifted_samples"] == 24_000


def test_pause_without_rtp_advance_is_placed_by_arrival() -> None:
    """Measured in the capture spike: a pause advances RTP by only one frame."""
    log = Log()
    tl = TrackTimeline(0, log)
    tl.push(1, 1, 0, 0, VOICE)
    tl.push(1, 2, 960, 960 + 28_800, VOICE)  # 600 ms pause, RTP moved 20 ms
    assert log.voice_positions(0) == [0, 960 + 28_800]
    assert tl.stats["pause_resyncs"] == 1


def test_jitter_below_late_threshold_keeps_rtp_placement() -> None:
    log = Log()
    tl = TrackTimeline(0, log)
    tl.push(1, 1, 0, 0, VOICE)
    tl.push(1, 2, 960, 960 + 1_536, VOICE)  # 32 ms late, the spike's worst jitter
    assert log.voice_positions(0) == [0, 960]
    assert tl.stats["pause_resyncs"] == 0


def test_early_resync_when_arrival_far_ahead_of_rtp() -> None:
    log = Log()
    tl = TrackTimeline(0, log)
    tl.push(1, 1, 0, 0, VOICE)
    tl.push(1, 2, 960 + 3 * 48_000, 960, VOICE)  # RTP claims 3 s passed, arrival 20 ms
    assert log.voice_positions(0) == [0, 960]
    assert tl.stats["early_resyncs"] == 1


def test_new_ssrc_starts_a_new_burst() -> None:
    log = Log()
    tl = TrackTimeline(0, log)
    tl.push(1, 1, 0, 0, VOICE)
    tl.push(2, 1, 999_999, 48_000, VOICE)
    assert log.voice_positions(0) == [0, 48_000]
    assert tl.stats["ssrc_changes"] == 1


def test_advance_to_emits_whole_frames_only() -> None:
    log = Log()
    tl = TrackTimeline(1000, log)
    tl.advance_to(1000 + 960 * 3 + 500)
    assert [f[0] for f in log.frames] == [SILENCE_FRAME] * 3
    assert tl.position == 1000 + 960 * 3
