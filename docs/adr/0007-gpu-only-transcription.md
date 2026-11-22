# 0007 — GPU-only transcription by default; NVIDIA libraries as an extra

- Status: Accepted
- Date: 2026-11-21
- Amends: 0005 (removes the silent CPU fallback)

## Context

The first real transcriptions were very slow. Investigation found that the
NVIDIA driver was present, but CTranslate2 also needs **cuBLAS 12** and the
**cuDNN 9** sub-libraries, which neither the driver nor the `ctranslate2` wheel
provides (`Library cublas64_12.dll is not found`). The adapter silently fell
back to `large-v3` on the CPU. The run record also showed `cuda`, because the
device was captured before the fallback happened. The earlier "GPU works" result
from the slow test was wrong for the same reason.

Measured on the development machine (RTX 4090, synthetic 5-minute speech track,
English):

| Configuration | Speed (× real time) | Accuracy check |
|---|---|---|
| large-v3, CPU int8, beam 5 (what ran) | 0.9× | correct |
| large-v3, GPU float16, beam 5 | 11.7× | correct |
| large-v3, GPU float16, beam 1 (greedy) | 29.4× | correct on this test |
| large-v3, GPU int8_float16, beam 5 | 3.5× | correct (slower than float16 here) |
| large-v3, GPU, BatchedInferencePipeline ×16 | 308× | **dropped ~90% of the speech**; rejected |

End to end through `historia transcribe`, a synthetic 10-minute, 3-speaker
session (30 min of track audio) took 68 s, about 24× real time, because voice
activity detection skips each track's silence.

## Decision

- **No silent CPU fallback** (user decision). `device=auto` (the default) and
  `cuda` require a working NVIDIA GPU. A missing GPU or broken CUDA libraries
  raise `SttDeviceError` with repair instructions *before any audio is processed*:
  the model runs a 1-second self-test at load time. CPU transcription happens only
  when chosen explicitly (`--device cpu` / "CPU (very slow)" in the window, behind
  a confirmation), and it carries a loud warning in the output and the run
  record.
- **CUDA libraries:** a `cuda` extra installs `nvidia-cublas-cu12` (≤ 12.9.2.10,
  the newest version with Windows wheels) and `nvidia-cudnn-cu12` 9.x (~1.2 GB).
  The installer and `Historia.cmd` add it automatically when `nvidia-smi` exists.
  `Historia.cmd` syncs with `--inexact` so it never removes the extra.
  `transcription/cuda_libs.py` puts those DLLs on the search path and preloads
  them before `ctranslate2` loads.
- **Settings:** float16, beam 5 on the GPU (accuracy first). `large-v3-turbo` is
  offered in the model list.
- **Progress:** STT adapters report fractional progress per window (segments are
  decoded lazily). Runs report stage, fraction, track n/m, elapsed time, time
  left, and speed. The CLI prints `stage:` / `session:` / `progress:` lines, which
  the window turns into a progress bar. One worker process transcribes all queued
  sessions, so the model loads once.
- **Provenance fix:** `run.json` records the STT description after the model has
  loaded and again when the run ends.

## Consequences

- PCs without an NVIDIA GPU can record normally but must opt in to slow CPU
  transcription (or a future, consented cloud adapter).
- Greedy decoding (beam 1, ~2.5× faster) is **rejected** (user decision,
  2026-11-21). Table audio is expected to be hard (crosstalk, accents, mixed
  languages, fantasy names), which is where beam search matters most. Beam 5
  stays the only decoding mode; don't offer a "fast" setting.
- Possible future speed-ups, not adopted: `large-v3-turbo` (offered as a model,
  not benchmarked here), or batched inference once its dropped-speech behavior is
  understood.
