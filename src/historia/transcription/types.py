"""Provider-independent speech-to-text types (the STT port).

Audio goes in as 16 kHz mono float32 for one window of one participant's track;
segments come out with times in seconds relative to the window. ``raw`` holds the
provider's complete response, which is persisted before anything is normalized.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

STT_SAMPLE_RATE = 16_000


@dataclass(frozen=True)
class SttWord:
    start_s: float
    end_s: float
    text: str
    probability: float | None = None


@dataclass(frozen=True)
class SttSegment:
    start_s: float
    end_s: float
    text: str
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    words: tuple[SttWord, ...] = ()


@dataclass(frozen=True)
class SttOutput:
    segments: list[SttSegment]
    language: str | None = None
    language_probability: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class SpeechToText(Protocol):
    def describe(self) -> dict[str, Any]:
        """Provider, model, settings, versions, and device actually used."""
        ...

    def transcribe(self, audio: np.ndarray) -> SttOutput:
        """Transcribe 16 kHz mono float32 audio."""
        ...
