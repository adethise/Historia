"""Decode a span of the session timeline from the immutable Ogg Opus chunks.

Audio is placed exactly as STT sees it (``transcription.audio.decode_window``):
decoded sample *N* of a chunk sits at ``chunk.start_sample + N``, and gaps play
as silence. Output is 48 kHz mono float32, in memory only.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

import av
import numpy as np

from historia.core.models import SAMPLE_RATE, ns_to_samples
from historia.transcription.audio import overlapping

PLAYBACK_RATE = SAMPLE_RATE  # 48 kHz: the session timeline's own rate
DEFAULT_PAD_NS = 300_000_000  # pre- and post-roll
LIMIT = 0.98


@lru_cache(maxsize=32)
def _decode_chunk(path: str) -> np.ndarray:
    """A whole chunk at 48 kHz mono. Chunks are immutable, so caching is safe."""
    resampler = av.AudioResampler(format="flt", layout="mono", rate=PLAYBACK_RATE)
    parts: list[np.ndarray] = []
    with av.open(path) as container:
        for frame in container.decode(audio=0):
            parts.extend(f.to_ndarray().reshape(-1) for f in resampler.resample(frame))
    parts.extend(f.to_ndarray().reshape(-1) for f in resampler.resample(None))
    out = np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, np.float32)
    out.setflags(write=False)
    return out


def track_span(
    session_dir: Path, chunks: list[dict[str, Any]], start_sample: int, end_sample: int
) -> np.ndarray:
    """One track's audio for session samples ``[start_sample, end_sample)``."""
    out = np.zeros(max(0, end_sample - start_sample), dtype=np.float32)
    for c in overlapping(chunks, start_sample, end_sample):
        audio = _decode_chunk(str(session_dir / c["path"]))
        dst = c["start_sample"] - start_sample
        src = 0
        if dst < 0:
            src, dst = -dst, 0
        n = min(len(audio) - src, len(out) - dst, c["sample_count"] - src)
        if n > 0:
            out[dst : dst + n] = audio[src : src + n]
    return out


def mix(tracks: Iterable[np.ndarray]) -> np.ndarray:
    """Sum equal-length tracks; scale down only if the sum would clip."""
    arrays = list(tracks)
    if not arrays:
        return np.zeros(0, np.float32)
    total = np.sum(arrays, axis=0, dtype=np.float32)
    peak = float(np.max(np.abs(total))) if len(total) else 0.0
    if peak > LIMIT:
        total *= LIMIT / peak
    return total


def padded_bounds(start_ns: int, end_ns: int, pad_ns: int = DEFAULT_PAD_NS) -> tuple[int, int]:
    """Sample bounds with pre/post-roll, never before the session origin."""
    return max(0, ns_to_samples(start_ns - pad_ns)), ns_to_samples(end_ns + pad_ns)


def render_span(
    session_dir: Path,
    track_chunks: dict[str, list[dict[str, Any]]],
    start_sample: int,
    end_sample: int,
) -> np.ndarray:
    """The given tracks over one span: a single track as is, several mixed."""
    rendered = [
        track_span(session_dir, ch, start_sample, end_sample) for ch in track_chunks.values()
    ]
    return rendered[0] if len(rendered) == 1 else mix(rendered)
