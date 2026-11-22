"""Deterministic STT stand-in: one segment per loud region of the audio."""

from __future__ import annotations

import time
from typing import Any

import numpy as np

from historia.transcription.types import STT_SAMPLE_RATE, SttOutput, SttSegment, SttWord


class EnergyStt:
    def __init__(self, fail_on_call: int | None = None, delay_s: float = 0.0, on_call: Any = None):
        self.calls = 0
        self.fail_on_call = fail_on_call
        self.delay_s = delay_s
        self.on_call = on_call
        self.window_lengths: list[float] = []

    def describe(self) -> dict[str, Any]:
        return {"provider": "fake-energy", "model": "none", "settings": {}}

    def transcribe(self, audio: np.ndarray, progress: Any = None) -> SttOutput:
        self.calls += 1
        if progress:
            progress(0.5)
        self.window_lengths.append(len(audio) / STT_SAMPLE_RATE)
        if self.on_call:
            self.on_call(self.calls)
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.fail_on_call == self.calls:
            raise RuntimeError("simulated STT provider failure")
        win = STT_SAMPLE_RATE // 100
        n = len(audio) // win
        loud = np.sqrt((audio[: n * win].reshape(n, win) ** 2).mean(axis=1)) > 0.05
        segments, start = [], None
        for i, v in enumerate(list(loud) + [False]):
            if v and start is None:
                start = i
            elif not v and start is not None:
                s, e = start / 100, i / 100
                text = f"speech {len(segments) + 1}"
                segments.append(SttSegment(s, e, text, -0.2, 0.01, (SttWord(s, e, text, 0.9),)))
                start = None
        raw = {"segments": [{"start": s.start_s, "end": s.end_s, "text": s.text} for s in segments]}
        if progress:
            progress(1.0)
        return SttOutput(segments, "en", 1.0, raw)
