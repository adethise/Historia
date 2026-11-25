# 0008 — Transcript lines split at pauses; tuning from the first real session

- Status: Accepted; the line-splitting rule is replaced by 0012
- Date: 2026-11-22
- Amends: 0005 (transcript assembly; speed now measured on a real session)

## Context

The first real session (Kingmaker, 4 h 37 min, 5 players, French) was transcribed
with `large-v3`, float16, beam 5, VAD on, language auto. A read-only analysis of
the output (`segments.jsonl` and raw run output against the audio) found:

- **Speed:** 22.9 h of track audio in 59 min end to end, about 23× real time,
  matching the synthetic estimate (ADR 0007). The run did not record its own
  duration.
- **Language and hallucination:** all 140 windows were detected as French
  (p ≈ 0.998). No temperature fallbacks, no compression-ratio failures, no
  stock "subtitles/thanks for watching" lines, no duplicates at window seams.
  8.3% of words have probability < 0.5, mostly names and crosstalk.
- **Coverage:** 85–94% of energy-detected speech per track is covered by a
  transcript line. Only 23 bursts of 1.5 s or more (45 s in total) have no text.
  The uncovered remainder is mostly bursts under 1 s.
- **Timing (the real defect):** faster-whisper decodes the speech that VAD keeps
  as one joined stream. One STT segment can therefore span pauses of tens of
  seconds, up to 337 s. 512 lines were longer than 15 s, and their total length
  was 3.5× the speech they contained. 89% of lines were marked as overlapping
  another speaker, and replies made during a pause sorted after the whole line.

VAD settings were tried on the four 5-minute windows with the most uncovered
short bursts (threshold 0.5 / 0.35 / 0.25; minimum silence 2000 / 500 ms). The
newly covered bursts were word fragments at the edges of lines that already had
text, not new speech, and more line time fell on silence. There was no clear
gain.

## Decision

- **Transcript lines are split at pauses.** The export (`transcription/export.py`)
  splits an STT segment wherever two of its words are at least 1.5 s apart.
  - Each line keeps `stt_segment_id`, the raw pointer, and exact source chunk
    spans. An unsplit segment keeps its ID; split lines get IDs derived from it.
  - Raw output and the run's `segments.jsonl` are unchanged, so existing sessions
    are fixed by re-running `historia export`. No new transcription is needed.
  - A word "lasting" more than 2 s (silence folded in at a VAD seam) counts as 2 s
    when looking for a pause. The word's own timestamps stay as recorded.
  - A pause never splits a word: a line that would begin with a word piece
    (`'on` after `qu`) takes the piece before it, and still starts at its own
    first word.
- **Runs record their duration.**
  - `run.json` has `timing` (`duration_s`, `model_load_s`, `audio_s`, `speed_x`),
    and the manifest's run entry has `duration_s`.
  - The log has a "completed in H:MM:SS" line.
  - The CLI prints `done: … in H:MM:SS, N× real time` per session and
    `finished: … in H:MM:SS` for the batch. The window shows "Transcription
    finished in H:MM:SS".
- **Unchanged:** VAD defaults (threshold 0.5, minimum silence 2 s, padding
  400 ms), automatic language detection, beam 5, `condition_on_previous_text`
  off.

## Consequences

- On the real session: 7,103 lines (was 5,796); median 1.4 s; longest 21 s (was
  337 s); 2 lines over 15 s (was 512); 41% marked overlapping (was 89%). All
  45,944 words are kept, and line time off speech fell from 75% to 27%.
- Word timing at VAD seams is still imprecise. A word next to a pause can sit on
  the wrong side of it, which shows as a short orphan word at the end of a line.
  Fixing that properly needs per-chunk decoding or seam-aware alignment; revisit
  if Phase 2 review shows it matters.
- Names are the main accuracy loss. A per-Chronicle glossary passed as a prompt
  or hotwords (ADR 0005) is the next lever, and belongs with Phase 2 corrections.
