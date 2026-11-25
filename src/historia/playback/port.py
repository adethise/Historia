"""The audio output port (ADR 0011) and a fake for tests."""

from __future__ import annotations

from typing import Protocol

import numpy as np


class PlaybackUnavailable(Exception):
    """No usable output device or audio library; review continues without sound."""


class AudioOutput(Protocol):
    def play(self, samples: np.ndarray, rate: int) -> None:
        """Start playing (non-blocking), replacing anything already playing."""
        ...

    def stop(self) -> None: ...

    def position_s(self) -> float | None:
        """Seconds into the current buffer, or None when nothing is playing."""
        ...


class FakeOutput:
    """Records what it was asked to play; ``finish()`` ends the current buffer."""

    def __init__(self, fail: str | None = None):
        self.fail = fail
        self.played: list[tuple[np.ndarray, int]] = []
        self.stops = 0
        self._playing = False
        self.position = 0.0

    def play(self, samples: np.ndarray, rate: int) -> None:
        if self.fail:
            raise PlaybackUnavailable(self.fail)
        self.played.append((np.asarray(samples), rate))
        self._playing = True
        self.position = 0.0

    def stop(self) -> None:
        self.stops += 1
        self._playing = False

    def finish(self) -> None:
        self._playing = False

    def position_s(self) -> float | None:
        return self.position if self._playing else None
