# 0005 — Local speech-to-text with faster-whisper

- Status: Accepted; amended by 0007 (no silent CPU fallback; NVIDIA libraries;
  progress reporting) and 0008 (transcript lines split at pauses; real-session
  speed)
- Date: 2026-11-20

## Context

Phase 1 needs post-capture transcription that is retryable and never endangers
source audio. Cloud STT would upload every participant's voice, which is a
consent decision for the whole group (roadmap, Phase 1 risks). The user chose local
Whisper. The development machine has an NVIDIA RTX 4090 (24 GB). Operators may
have only a CPU.

## Decision

- **Engine:** faster-whisper 1.2 (CTranslate2 4.9), behind the provider-neutral
  `SpeechToText` port (`transcription/types.py`).
  - Model `auto`: `large-v3` on CUDA, `small` on CPU (int8).
  - If CUDA fails at load or first use, it falls back to CPU, and the fallback is
    recorded in the run.
  - Settings: beam size 5, VAD filter on, word timestamps,
    `condition_on_previous_text = False` (avoids repetition loops), language
    auto-detected unless set.
- **Per-track transcription:** each participant's track is transcribed on its own,
  so speaker attribution is inherited, never diarized.
- **Windows:** 10 min of audio plus a 30 s overlap.
  - Segments starting in the overlap are left to the next window.
  - A segment that runs into the decoded edge is redone from its own start.
  - Windows whose chunks hold only silence frames are skipped (no hallucinated
    text on silent tracks).
  - Segments that Whisper's own heuristic marks as likely silence
    (`no_speech_prob > 0.6` with `avg_logprob < -1`) are left out of the
    normalized output. They stay in the raw output.
- **Raw output first:** each window's complete response goes to
  `stt/<run>/raw/` before normalization. `run.json` records provider, model,
  device, versions, settings, inputs (chunk IDs and checksums), status, and times.
- **Retries:** each attempt is a new run. A worker killed mid-run leaves the
  session `transcribing`; the next run marks that run `abandoned` (session lock
  held, so nothing else is running).
- **Integrity:** input chunks are verified against their checksums before
  transcription. Changed evidence is never transcribed.
- **Process:** `historia transcribe` is its own process; the GUI will launch it as a
  subprocess. Killing it cannot touch audio (exit gate 5, tested by killing a
  worker mid-run).

## Consequences

- No audio leaves the machine. The first run downloads the chosen model from
  Hugging Face: `large-v3` is ~3 GB, `small` ~0.5 GB, `tiny` ~75 MB.
- A 4-hour, 5-player session is about 20 hours of track audio. With silent windows
  skipped, `large-v3` on the RTX 4090 should handle it in well under an hour. Not
  yet measured on a real session.
- Fantasy names will be misheard. Corrections belong to the Phase 2 overlay, and a
  campaign glossary may be passed as a prompt later without rewriting raw output.
- A cloud provider can be added later as another `SpeechToText` adapter, with an
  explicit group-consent step.
