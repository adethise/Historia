"""faster-whisper adapter (ADR 0005): local STT, no audio leaves the machine.

GPU policy (user decision, 2026-11-20): transcription on the CPU is far too slow to
be a silent fallback.

- ``device="auto"`` (default) or ``"cuda"`` requires a working NVIDIA GPU. If there
  is none, or its CUDA libraries are missing or broken, ``SttDeviceError`` is raised
  with instructions, before any audio is processed (a 1-second self-test runs at
  load time).
- ``device="cpu"`` must be chosen explicitly; it works but carries a loud warning
  (``self.warning``), which the CLI and the window display.

``model="auto"`` picks ``large-v3`` on the GPU and ``small`` on the CPU.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from collections.abc import Callable
from typing import Any

import numpy as np

from historia.redaction import redact
from historia.transcription.cuda_libs import enable_nvidia_libraries
from historia.transcription.types import STT_SAMPLE_RATE, SttOutput, SttSegment, SttWord

# Hugging Face's Windows symlink warning and tqdm bars are noise in our logs and the
# window's progress view; download status is reported as a stage instead.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

log = logging.getLogger(__name__)

CPU_DEFAULT = "small"
GPU_DEFAULT = "large-v3"
FIX_HINT = (
    "Fix: run scripts\\install.ps1 (it installs NVIDIA's CUDA libraries when an NVIDIA "
    "GPU is present), or 'uv sync --extra cuda', and update the NVIDIA driver. To "
    "transcribe on the CPU anyway, choose the CPU device explicitly (very slow)."
)
CPU_WARNING = (
    "Transcribing on the CPU. This is very slow: expect hours for a multi-hour session "
    "with large models. Use an NVIDIA GPU, or choose a smaller model (small, base)."
)


class SttDeviceError(RuntimeError):
    """The requested device cannot run transcription; nothing was processed."""


def cuda_device_count() -> int:
    enable_nvidia_libraries()
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count())
    except Exception:  # noqa: BLE001
        return 0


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


def _is_cuda_failure(error: BaseException) -> bool:
    text = str(error).lower()
    return any(s in text for s in ("cuda", "cublas", "cudnn", "library", "dll"))


class FasterWhisperStt:
    def __init__(
        self,
        model: str = "auto",
        device: str = "auto",
        compute_type: str = "default",
        language: str | None = None,
        beam_size: int = 5,
        vad_filter: bool = True,
        hotwords: str | None = None,
        initial_prompt: str | None = None,
        prompt_source: dict[str, Any] | None = None,
    ):
        """``hotwords`` / ``initial_prompt``: opt-in glossary guidance (ADR 0010).

        faster-whisper re-sends ``hotwords`` with every 30 s chunk but truncates them
        to 223 tokens; with ``condition_on_previous_text=False`` (our setting)
        ``initial_prompt`` only reaches the *first* 30 s of each ``transcribe`` call.
        Both facts are recorded in ``describe()`` so a run never claims more effect
        than it had. ``prompt_source`` records where the text came from (glossary
        revision)."""
        if device not in ("auto", "cuda", "cpu"):
            raise ValueError(f"unknown device {device!r}")
        self.warning: str | None = None
        if device == "cpu":
            self.device = "cpu"
            self.warning = CPU_WARNING
        else:
            if cuda_device_count() == 0:
                raise SttDeviceError(
                    "No usable NVIDIA GPU was found for transcription. " + FIX_HINT
                )
            self.device = "cuda"
        self.model_name = (
            model if model != "auto" else (GPU_DEFAULT if self.device == "cuda" else CPU_DEFAULT)
        )
        self.compute_type = compute_type
        if compute_type == "default":
            self.compute_type = "float16" if self.device == "cuda" else "int8"
        self.language = language
        self.beam_size = beam_size
        self.vad_filter = vad_filter
        self.hotwords = hotwords.strip() if hotwords and hotwords.strip() else None
        self.initial_prompt = (
            initial_prompt.strip() if initial_prompt and initial_prompt.strip() else None
        )
        self.prompt_source = prompt_source
        self._model: Any = None

    # -- model --------------------------------------------------------------------------

    def model_cached(self) -> bool:
        """True if the model files are already downloaded (no multi-GB wait)."""
        try:
            from faster_whisper.utils import _MODELS
            from huggingface_hub import try_to_load_from_cache

            repo = _MODELS.get(self.model_name, self.model_name)
            return isinstance(try_to_load_from_cache(repo, "model.bin"), str)
        except Exception:  # noqa: BLE001
            return False

    def load(self) -> None:
        """Load (downloading on first use) and, on the GPU, self-test with 1 s of audio."""
        if self._model is not None:
            return
        from faster_whisper import WhisperModel

        try:
            self._model = WhisperModel(
                self.model_name, device=self.device, compute_type=self.compute_type
            )
            if self.device == "cuda":
                segments, _ = self._model.transcribe(
                    np.zeros(STT_SAMPLE_RATE, np.float32),
                    language="en",
                    vad_filter=False,
                    beam_size=1,
                )
                list(segments)
        except Exception as e:
            self._model = None
            if self.device == "cuda" and _is_cuda_failure(e):
                raise SttDeviceError(
                    f"The NVIDIA GPU could not run transcription: "
                    f"{redact(str(e))[:300]}. {FIX_HINT}"
                ) from e
            raise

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
            "guidance": self._guidance(),
            "versions": {
                "faster-whisper": faster_whisper.__version__,
                "ctranslate2": ctranslate2.__version__,
            },
            "warning": self.warning,
        }

    def _token_count(self, text: str) -> int | None:
        tokenizer = getattr(self._model, "hf_tokenizer", None)
        if tokenizer is None:
            return None
        return len(tokenizer.encode(" " + text, add_special_tokens=False).ids)

    def _guidance(self) -> dict[str, Any] | None:
        """What glossary guidance this run really used, and its known limits."""
        if not self.hotwords and not self.initial_prompt:
            return None
        out: dict[str, Any] = {"source": self.prompt_source}
        if self.hotwords:
            limit = (getattr(self._model, "max_length", 448) // 2) - 1
            count = self._token_count(self.hotwords)
            out["hotwords"] = {
                "text": self.hotwords,
                "tokens": count,
                "token_limit": limit,
                "truncated": None if count is None else count > limit,
                "scope": "every 30 s decoding chunk",
            }
        if self.initial_prompt:
            out["initial_prompt"] = {
                "text": self.initial_prompt,
                "tokens": self._token_count(self.initial_prompt),
                "scope": "first 30 s of each transcribe() call only "
                "(condition_on_previous_text is off)",
            }
        return out

    # -- transcription ----------------------------------------------------------------------

    def transcribe(
        self, audio: np.ndarray, progress: Callable[[float], None] | None = None
    ) -> SttOutput:
        self.load()
        try:
            return self._transcribe(audio, progress)
        except RuntimeError as e:
            if self.device == "cuda" and _is_cuda_failure(e):
                raise SttDeviceError(
                    f"The NVIDIA GPU failed during transcription: {redact(str(e))[:300]}. "
                    f"{FIX_HINT}"
                ) from e
            raise

    def _transcribe(self, audio: np.ndarray, progress: Callable[[float], None] | None) -> SttOutput:
        duration = max(len(audio) / STT_SAMPLE_RATE, 1e-6)
        segments_iter, info = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=self.beam_size,
            vad_filter=self.vad_filter,
            word_timestamps=True,
            condition_on_previous_text=False,
            hotwords=self.hotwords,
            initial_prompt=self.initial_prompt,
        )
        segments = []
        for s in segments_iter:  # decoded lazily: report as each segment completes
            segments.append(s)
            if progress:
                progress(min(1.0, float(s.end) / duration))
        if progress:
            progress(1.0)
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
