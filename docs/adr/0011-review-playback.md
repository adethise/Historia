# 0011 — Playback of source spans for review

- Status: Accepted (user approved the Phase 2 plan, 2026-11-22)
- Date: 2026-11-22

## Context

A reviewer must hear the source behind any line or word: that speaker's track
alone, to check the words, or all tracks mixed, to check who spoke and in what
context. Audio is stored as 30 s Ogg Opus chunks on a 48 kHz session timeline
(ADR 0004). A line may cross chunk boundaries, and a line's track may have gaps.

Options checked on this machine:
- **QtMultimedia**: not in PySide6-Essentials (installed). It ships in
  PySide6-Addons, a download of well over 100 MB, with an FFmpeg backend.
  `QMediaPlayer` plays files, not arbitrary mixed spans. `QAudioSink` would work
  but brings the whole Addons package.
- **winsound** (standard library): plays WAV only from a file when asynchronous,
  with no position reporting and no clean partial stop. It would write decoded
  speech to temporary files.
- **sounddevice** (MIT, PortAudio): a small wheel with the PortAudio DLL bundled
  for Windows, depending on cffi. It plays NumPy buffers through a callback
  stream, which gives position reporting and immediate stop.

## Decision

- **Decode** spans with PyAV (already a dependency) directly from the chunks, at
  48 kHz mono, placed on the session timeline exactly as `decode_window` does
  for STT:
  - gaps play as silence;
  - pre- and post-roll default to 0.3 s and are adjustable.

  Mixing all speakers sums every track that overlaps the span, with a limiter
  to avoid clipping.
- **Output** goes through a small `AudioOutput` port: `play(samples, rate,
  on_position, on_finished)` and `stop()`.
  - The adapter uses `sounddevice`.
  - Tests use a fake that records what it was asked to play.
  - Decoded audio lives only in memory.
- **Failures are visible.** If there is no output device, or PortAudio fails,
  the line shows "playback unavailable: …" and review continues. Playback is
  never on the recording path.
- Playback speed control and waveform display are deferred.

## Consequences

- One small new dependency (`sounddevice` plus `cffi`) instead of a large Qt
  add-on.
- Spans play exactly as stored: no re-encoded copies, nothing written to disk.
- PortAudio behaviour on other operators' PCs (WASAPI or MME device selection)
  is untested. If it proves unreliable, `QAudioSink` from PySide6-Addons can
  replace the adapter behind the same port.
