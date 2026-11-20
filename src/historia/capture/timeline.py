"""Places one speaker's Opus packets on the shared session timeline (ADR 0004).

Discord sends nothing while a user is silent, so the gaps must be made explicit or
tracks drift apart. Rules:

- Positions are absolute 48 kHz sample indices from the session origin.
- A packet continuing a burst (same SSRC, small RTP step) is placed by its RTP
  timestamp relative to the previous packet; RTP is the sender's own sample clock.
- A packet starting a new burst, or whose RTP placement disagrees with arrival time
  by more than ``resync_samples``, is placed by arrival time.
- Gaps are filled with 20 ms Opus silence frames (rounded to the nearest frame).
- Real audio is never dropped for timing reasons: if a packet's slot is already
  written, it is appended at the current position and the shift is counted. Only
  exact duplicates and packets slightly older (reordered, <= 100 sequence numbers
  behind) than one already written are dropped (counted). A larger backward jump is
  treated as a sender restart and placed by arrival.
- ``advance_to`` fills silence up to a point so silent tracks keep moving; callers
  pass ``now - jitter lag`` so that slightly late packets still find their slot.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable

from historia.capture.opus import SILENCE_FRAME, SILENCE_SAMPLES, packet_samples

EmitFn = Callable[[bytes, int, bool], None]  # (opus packet, samples, is_silence)

MAX_BURST_RTP_STEP = 48_000 * 5  # an RTP step above 5 s means a new burst
DEFAULT_RESYNC = 48_000  # 1 s disagreement between RTP and arrival forces resync
MAX_REORDER_BEHIND = 100  # up to 2 s of packets behind = reordered/old; further = restart


class TrackTimeline:
    def __init__(self, start_sample: int, emit: EmitFn, resync_samples: int = DEFAULT_RESYNC):
        self.position = start_sample
        self._emit = emit
        self._resync = resync_samples
        self._last: tuple[int, int, int, int] | None = None  # ssrc, seq, rtp, target
        self.stats: Counter[str] = Counter()

    def _fill_silence_until(self, target: int) -> None:
        gap = target - self.position
        frames = (gap + SILENCE_SAMPLES // 2) // SILENCE_SAMPLES
        for _ in range(max(0, frames)):
            self._emit(SILENCE_FRAME, SILENCE_SAMPLES, True)
            self.position += SILENCE_SAMPLES
            self.stats["silence_frames"] += 1

    def push(self, ssrc: int, seq: int, rtp_ts: int, arrival_sample: int, data: bytes) -> None:
        samples = packet_samples(data)
        target = arrival_sample
        if self._last is not None and self._last[0] == ssrc:
            _, last_seq, last_rtp, last_target = self._last
            d_seq = (seq - last_seq) & 0xFFFF
            behind = 0x10000 - d_seq if d_seq >= 0x8000 else 0
            if d_seq == 0 or 0 < behind <= MAX_REORDER_BEHIND:
                self.stats["dropped_duplicate_or_old"] += 1
                return
            d_rtp = (rtp_ts - last_rtp) & 0xFFFFFFFF
            if behind:
                # Far behind: a sender restart, not reordering. Never drop real audio;
                # place it by arrival as a new burst.
                self.stats["seq_restarts"] += 1
            elif d_rtp <= MAX_BURST_RTP_STEP:
                rtp_target = last_target + d_rtp
                if abs(rtp_target - arrival_sample) <= self._resync:
                    target = rtp_target
                else:
                    self.stats["resyncs"] += 1
        elif self._last is not None:
            self.stats["ssrc_changes"] += 1

        if target > self.position:
            self._fill_silence_until(target)
        overlap = self.position - target
        if overlap > 0:
            self.stats["shifted_packets"] += 1
            self.stats["shifted_samples"] += overlap

        self._emit(data, samples, False)
        self.position += samples
        self.stats["packets"] += 1
        self._last = (ssrc, seq, rtp_ts, target)

    def advance_to(self, sample: int) -> None:
        """Fill whole silence frames while the next frame still ends by ``sample``."""
        while self.position + SILENCE_SAMPLES <= sample:
            self._emit(SILENCE_FRAME, SILENCE_SAMPLES, True)
            self.position += SILENCE_SAMPLES
            self.stats["silence_frames"] += 1
