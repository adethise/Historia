"""PortAudio output through ``sounddevice`` (ADR 0011).

``sounddevice.play`` is non-blocking and replaces any running playback, which is
exactly what review needs. Position is the wall-clock time since start, clipped
to the buffer length; the GUI polls it with a timer, so no audio-thread callback
ever touches Qt.

If the device refuses 48 kHz (some MME drivers), the buffer is resampled to the
device's default rate.
"""

from __future__ import annotations

import contextlib
import time
from typing import Any

import numpy as np

from historia.playback.port import PlaybackUnavailable


def _resample(samples: np.ndarray, rate: int, target: int) -> np.ndarray:
    if rate == target or len(samples) == 0:
        return samples
    n = max(1, round(len(samples) * target / rate))
    x_new = np.linspace(0, len(samples) - 1, n)
    return np.interp(x_new, np.arange(len(samples)), samples).astype(np.float32)


class SoundDeviceOutput:
    def __init__(self) -> None:
        try:
            import sounddevice
        except Exception as e:  # noqa: BLE001 - missing PortAudio DLL, broken install
            raise PlaybackUnavailable(f"audio library unavailable: {e}") from e
        self._sd: Any = sounddevice
        self._started: float | None = None
        self._duration = 0.0

    def play(self, samples: np.ndarray, rate: int) -> None:
        sd = self._sd
        data = np.ascontiguousarray(samples, dtype=np.float32)
        try:
            sd.play(data, rate)
        except Exception as first:  # noqa: BLE001 - PortAudioError and friends
            try:
                target = int(sd.query_devices(kind="output")["default_samplerate"])
                sd.play(_resample(data, rate, target), target)
            except Exception as e:  # noqa: BLE001
                raise PlaybackUnavailable(f"cannot play audio: {first}; {e}") from e
        self._started = time.monotonic()
        self._duration = len(data) / rate

    def stop(self) -> None:
        self._started = None
        with contextlib.suppress(Exception):  # stopping must never raise into the UI
            self._sd.stop()

    def position_s(self) -> float | None:
        if self._started is None:
            return None
        pos = time.monotonic() - self._started
        if pos >= self._duration:
            self._started = None
            return None
        return pos
