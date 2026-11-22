"""Decode a stretch of a track's Ogg Opus chunks into 16 kHz mono for STT.

Derived audio is disposable: it lives only in memory and is rebuilt from the
immutable chunks on every run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import av
import numpy as np

from historia.transcription.types import STT_SAMPLE_RATE

RATIO = 48_000 // STT_SAMPLE_RATE  # 3


def decode_chunk_16k(path: Path) -> np.ndarray:
    resampler = av.AudioResampler(format="flt", layout="mono", rate=STT_SAMPLE_RATE)
    parts: list[np.ndarray] = []
    with av.open(str(path)) as container:
        for frame in container.decode(audio=0):
            parts.extend(f.to_ndarray().reshape(-1) for f in resampler.resample(frame))
    parts.extend(f.to_ndarray().reshape(-1) for f in resampler.resample(None))
    return np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, np.float32)


def overlapping(chunks: list[dict[str, Any]], start: int, end: int) -> list[dict[str, Any]]:
    return [
        c
        for c in chunks
        if c["start_sample"] < end and c["start_sample"] + c["sample_count"] > start
    ]


def decode_window(
    session_dir: Path, chunks: list[dict[str, Any]], start_sample: int, end_sample: int
) -> np.ndarray:
    """16 kHz mono audio for session samples ``[start_sample, end_sample)`` (48 kHz)."""
    out = np.zeros((end_sample - start_sample) // RATIO, dtype=np.float32)
    for c in overlapping(chunks, start_sample, end_sample):
        audio = decode_chunk_16k(session_dir / c["path"])
        dst = (c["start_sample"] - start_sample) // RATIO
        src = 0
        if dst < 0:
            src, dst = -dst, 0
        n = min(len(audio) - src, len(out) - dst)
        if n > 0:
            out[dst : dst + n] = audio[src : src + n]
    return out


def has_speech(chunks: list[dict[str, Any]]) -> bool:
    """False only when every chunk is known to contain nothing but silence frames.

    Recovered chunks have unknown packet counts (0) and are treated as speech.
    """
    return any(c["packet_count"] == 0 or c["packet_count"] > c["silence_frames"] for c in chunks)
