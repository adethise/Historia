"""Synthetic audio helpers: real Opus packets from a sine tone, and Ogg decoding."""

from __future__ import annotations

from pathlib import Path

import av
import numpy as np

SR = 48_000
FRAME = 960


def encode_tone(seconds: float, freq: float = 440.0, amplitude: float = 0.4) -> list[bytes]:
    """Encode a stereo sine tone into 20 ms Opus packets with libopus."""
    ctx = av.CodecContext.create("libopus", "w")
    ctx.sample_rate = SR
    ctx.layout = "stereo"
    ctx.format = "s16"
    ctx.bit_rate = 64_000
    n = int(seconds * SR) // FRAME * FRAME
    t = np.arange(n) / SR
    mono = (amplitude * np.sin(2 * np.pi * freq * t) * 32767).astype(np.int16)
    interleaved = np.repeat(mono, 2)
    packets: list[bytes] = []
    for i in range(0, n, FRAME):
        part = interleaved[2 * i : 2 * (i + FRAME)].reshape(1, -1)
        frame = av.AudioFrame.from_ndarray(part, format="s16", layout="stereo")
        frame.sample_rate = SR
        frame.pts = i
        packets.extend(bytes(p) for p in ctx.encode(frame))
    packets.extend(bytes(p) for p in ctx.encode(None))
    return packets[: n // FRAME]


def ogg_packets(path: Path) -> list[bytes]:
    """The Opus packets inside an Ogg Opus file, in order."""
    with av.open(str(path)) as container:
        return [bytes(p) for p in container.demux(audio=0) if p.size]


def decode_ogg(path: Path) -> np.ndarray:
    """Decode an Ogg Opus file to a mono float array at 48 kHz."""
    parts = []
    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        for frame in container.decode(stream):
            arr = frame.to_ndarray()
            if arr.ndim == 2 and frame.format.is_planar:
                arr = arr.mean(axis=0)
            elif arr.ndim == 2:
                arr = arr.reshape(-1, len(frame.layout.channels)).mean(axis=1)
            parts.append(arr.astype(np.float32))
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)


def loud_regions(signal: np.ndarray, threshold: float = 0.05, window: int = 480) -> list[int]:
    """Start sample of each region where 10 ms RMS rises above ``threshold``."""
    n = len(signal) // window
    rms = np.sqrt((signal[: n * window].reshape(n, window) ** 2).mean(axis=1))
    loud = rms > threshold
    starts = [i * window for i in range(n) if loud[i] and (i == 0 or not loud[i - 1])]
    return starts
