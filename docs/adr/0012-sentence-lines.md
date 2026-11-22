# 0012 — Transcript lines follow sentences

- Status: Accepted
- Date: 2026-11-22
- Amends: 0008 (replaces its line-splitting rule; its run timing and tuning stand)

## Context

ADR 0008 split STT segments wherever two words were at least 1.5 s apart. That
fixed segments spanning minutes, but the first use of the Review tab on the real
session (2026-11-22) showed the opposite defect:

- Sentences were cut into fragments: "Je suis certain de ne pas avoir des
  cauchemars" / "là-dessus. Bon, Anastasia n'aurait pas eu" / "de cauchemars,
  c'est déjà ça."
- 7,103 lines to read, many of one or two words ("sont", "dangereux"). A word
  alone does not tell a reviewer what the speaker meant.
- A pause could still separate a stem from its word piece across lines ("C" /
  "'est vrai").

Whisper's segments are not sentences either: with VAD on, one segment can join
speech across long silences, and a sentence can run over two segments.

Measured on the real session (45,944 words): only 2,311 words end with sentence
punctuation, so punctuation alone would leave run-on lines of minutes.

## Decision

Lines are rebuilt per track from the words of all its STT segments
(`transcription/export.py`, `track_lines`, rule `sentence@1`):

- A line ends after a word with sentence-final punctuation (`. ? ! …`, also
  when followed by a closing quote), or before a pause of at least 3 s
  (`PAUSE_NS`). Word ends are capped at 2 s as before (`MAX_WORD_NS`).
- Never inside a word, before closing punctuation, or right after an opening
  quote or bracket. When a pause falls before a word piece, the stem moves to the
  new line, which still starts at its first own word.
- A fragment of at most two words without final punctuation joins the line that
  continues it, if that line starts in lowercase in the same STT segment, within
  12 s (`FRAGMENT_GAP_NS`): "ça" … "va on a un score…".
- A line longer than 20 s (`MAX_LINE_NS`) is split at its longest pause, a pause
  after a comma counting slightly more.
- A line that is exactly one STT segment keeps that segment's ID, text and source
  spans. Other lines get IDs derived from their first segment and first word, and
  list every segment they draw from (`stt_segment_ids`, `source.stt_raw_refs`).
  Lines spanning segments take their chunk spans from the track's chunk journal.
- The export schema becomes 2. The review base records the rule
  (`line_rule.rule = "sentence@1"`).

Raw output and run segments are unchanged; `historia export` rebuilds the
transcript with the new rule. A session whose review base already exists keeps
its frozen lines (ADR 0009): moving corrections to new lines is still deferred.

## Consequences

- Real session: 4,036 lines (was 7,103), median 2.1 s, longest 21 s, 434
  one-word lines (mostly interjections), all words kept, built in 0.3 s.
- Replies made during a short pause now sort after the whole sentence, not in
  the middle of it. The ⇄ mark and `overlaps_with` still record the overlap.
  58% of lines overlap another speaker (was 41%).
- Word timing at VAD seams is still imprecise. The fragment rule hides most of
  it, but a sentence can still break at a misplaced word.
- The thresholds were chosen by reading the first five minutes of the real
  session and the counts above, not against a reviewed reference. Revisit them
  once reviewed sessions exist.
