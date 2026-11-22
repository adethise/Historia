"""Play what a reviewer selected: a line, a word, or any span (ADR 0011)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from historia.core.models import samples_to_ns
from historia.playback.decode import DEFAULT_PAD_NS, PLAYBACK_RATE, padded_bounds, render_span
from historia.playback.port import AudioOutput, PlaybackUnavailable
from historia.transcription.audio import overlapping


@dataclass(frozen=True)
class Playing:
    start_sample: int  # session timeline position of the buffer's first sample
    end_sample: int
    track_ids: tuple[str, ...]

    def offset_ns_at(self, position_s: float) -> int:
        """Session offset for a playback position."""
        return samples_to_ns(self.start_sample + round(position_s * PLAYBACK_RATE))


class Player:
    def __init__(self, output: AudioOutput | None, session_dir: Path, tracks: dict[str, list]):
        """``tracks``: track id -> chunk records (loaded by the caller)."""
        self.output = output
        self.session_dir = session_dir
        self.tracks = tracks
        self.current: Playing | None = None

    def play(
        self,
        start_ns: int,
        end_ns: int,
        *,
        track_id: str | None = None,
        pad_ns: int = DEFAULT_PAD_NS,
    ) -> Playing:
        """One track (``track_id``) or, if None, every track with audio in the span."""
        if self.output is None:
            raise PlaybackUnavailable("no audio output is available on this computer")
        start, end = padded_bounds(start_ns, end_ns, pad_ns)
        if track_id is not None:
            chosen = {track_id: self.tracks[track_id]}
        else:
            chosen = {t: ch for t, ch in self.tracks.items() if overlapping(ch, start, end)}
        if not chosen:
            raise PlaybackUnavailable("no recorded audio in this span")
        samples = render_span(self.session_dir, chosen, start, end)
        self.output.play(samples, PLAYBACK_RATE)
        self.current = Playing(start, end, tuple(chosen))
        return self.current

    def stop(self) -> None:
        self.current = None
        if self.output is not None:
            self.output.stop()

    def position_ns(self) -> int | None:
        """Session offset being played now, or None when idle."""
        if self.output is None or self.current is None:
            return None
        pos = self.output.position_s()
        if pos is None:
            self.current = None
            return None
        return self.current.offset_ns_at(pos)


def player_for(review: Any, output: AudioOutput | None) -> Player:
    """A Player over every track of a ``ReviewSession``."""
    tracks = {t["id"]: review.track_chunks(t["id"]) for t in review.manifest.get("tracks", [])}
    return Player(output, review.vault.root, tracks)
