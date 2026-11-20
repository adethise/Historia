"""faster-whisper adapter (ADR 0005): local STT, no audio leaves the machine.

``model="auto"`` picks ``large-v3`` on a CUDA GPU and ``small`` on CPU. If CUDA
cannot be used (no GPU, or the cuBLAS/cuDNN libraries are missing), it falls back to
CPU int8 and records that in ``describe()``.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

import numpy as np

from historia.transcription.types import SttOutput, SttSegment, SttWord

log = logging.getLogger(__name__)

CPU_DEFAULT = "small"
GPU_DEFAULT = "large-v3"


def _cuda_available() -> bool:
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count() > 0
    except Exception:  # noqa: BLE001
        return False


def _plain(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {k: _plain(v) for k, v in dataclasses.asdict(obj).items()}
    if hasattr(obj, "_asdict"):
        return {k: _plain(v) for k, v in obj._asdict().items()}
    if isinstance(obj, list | tuple):
        return [_plain(v) for v in obj]
    if isinstance(obj, np.generic):
        return obj.item()
    return obj


class FasterWhisperStt:
    def __init__(
        self,
        model: str = "auto",
        device: str = "auto",
        compute_type: str = "default",
        language: str | None = None,
        beam_size: int = 5,
        vad_filter: bool = True,
    ):
        cuda = _cuda_available() if device in ("auto", "cuda") else False
        self.device = "cuda" if (device == "cuda" or (device == "auto" and cuda)) else "cpu"
        self.model_name = (
            model if model != "auto" else (GPU_DEFAULT if self.device == "cuda" else CPU_DEFAULT)
        )
        self.compute_type = compute_type
        self.language = language
        self.beam_size = beam_size
        self.vad_filter = vad_filter
        self.fallback: str | None = None
        self._model: Any = None

    def _load(self) -> Any:
        if self._model is None:
            from faster_whisper import WhisperModel

            compute = self.compute_type
            if self.device == "cpu" and compute == "default":
                compute = "int8"
            self._model = WhisperModel(self.model_name, device=self.device, compute_type=compute)
        return self._model

    def _fall_back_to_cpu(self, error: Exception) -> None:
        log.warning("CUDA unavailable for STT (%s); falling back to CPU", type(error).__name__)
        self.fallback = f"cuda failed ({type(error).__name__}: {error}); using cpu int8"
        self.device, self.compute_type, self._model = "cpu", "int8", None

    def describe(self) -> dict[str, Any]:
        import ctranslate2
        import faster_whisper

        return {
            "provider": "faster-whisper",
            "model": self.model_name,
            "device": self.device,
            "compute_type": self.compute_type,
            "language": self.language or "auto",
            "beam_size": self.beam_size,
            "vad_filter": self.vad_filter,
            "word_timestamps": True,
            "condition_on_previous_text": False,
            "versions": {
                "faster-whisper": faster_whisper.__version__,
                "ctranslate2": ctranslate2.__version__,
            },
            "fallback": self.fallback,
        }

    def transcribe(self, audio: np.ndarray) -> SttOutput:
        try:
            return self._transcribe(audio)
        except RuntimeError as e:
            if self.device != "cuda" or not any(
                s in str(e).lower() for s in ("cuda", "cublas", "cudnn", "library")
            ):
                raise
            self._fall_back_to_cpu(e)
            return self._transcribe(audio)

    def _transcribe(self, audio: np.ndarray) -> SttOutput:
        model = self._load()
        segments_iter, info = model.transcribe(
            audio,
            language=self.language,
            beam_size=self.beam_size,
            vad_filter=self.vad_filter,
            word_timestamps=True,
            condition_on_previous_text=False,
        )
        segments = list(segments_iter)
        raw = {"info": _plain(info), "segments": [_plain(s) for s in segments]}
        raw["info"].pop("all_language_probs", None)
        out = [
            SttSegment(
                start_s=float(s.start),
                end_s=float(s.end),
                text=s.text,
                avg_logprob=float(s.avg_logprob),
                no_speech_prob=float(s.no_speech_prob),
                words=tuple(
                    SttWord(float(w.start), float(w.end), w.word, float(w.probability))
                    for w in (s.words or [])
                ),
            )
            for s in segments
        ]
        return SttOutput(out, info.language, float(info.language_probability), raw)
