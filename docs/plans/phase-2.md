# Phase 2 plan — review and correction

Status: approved by the user on 2026-11-22, with two additions, both reflected
below:
- **The corrected transcript is the reference.** Later information extraction
  (Phase 3+) reads the Phase 2 effective transcript. Keeping the Phase 1 output
  is acceptable but not a requirement (ADR 0009).
- **Review knowledge must be durable.** If a review updates the glossary, that
  glossary must still be usable after restoring an earlier backup and
  transcribing the same session again (ADR 0010: a Chronicle-level glossary
  with a per-user mirror, union reconcile on open, and export/import).

## Context

Phase 1 is merged. One real session exists (Kingmaker, 4 h 37 min, 5 speakers,
French, 7,103 transcript lines). Phase 2 (`docs/roadmap.md`) makes transcripts
trustworthy:
- hear the source of any line;
- correct text, speakers, bounds and names in an append-only overlay;
- build the campaign glossary while reviewing;
- export and delete with a preview.

The design study `docs/plans/phase-2-design.md` explored and criticized the
options against the real session and a pilot on its audio. Its findings that
shape this plan:
- Names are the main error, and **Whisper is confident when it is wrong on
  them**, so confidence flags can't be the main error finder.
- **Name cluster cards** with reviewed bulk correction cover the measured errors
  with a few decisions.
- **Glossary use in STT is unproven.** `initial_prompt` would affect only the
  first 30 s of each window under our settings, and `hotwords` changed half of
  the control lines in the pilot. It is opt-in, comparative and measured, and
  never the default.
- **Corrections attach to a frozen review base** (ADR 0009), so re-exports and
  re-runs can't orphan them.
- **The review produces the reference data** that STT experiments are measured
  against (`historia eval`).

Decisions: ADR 0009 (overlay), 0010 (glossary and suggestions), 0011 (playback).

## Architecture

New packages, keeping the Phase 1 layering (core logic has no Qt imports;
adapters are behind ports):

```text
src/historia/
├── review/
│   ├── base.py         # create/open the frozen base (corrections/base.json, lines.jsonl)
│   ├── journal.py      # correction events: append, read, validate
│   ├── fold.py         # effective transcript at revision n; conflicts reported
│   ├── effective.py    # effective.jsonl / effective.md / effective.json export
│   ├── glossary.py     # Chronicle glossary journal + fold
│   ├── matching.py     # folding, French phonetic key, edit distance, tokens
│   ├── suggestions.py  # known-variant, name clusters, occurrence lists, alt readings
│   ├── flags.py        # bleed pairs, low-confidence words, long lines, audit sample
│   └── manage.py       # export/deletion planning (preview) and execution
├── playback/
│   ├── decode.py       # span → 48 kHz mono (one track or mixed)
│   ├── port.py         # AudioOutput protocol
│   └── sd_output.py    # sounddevice adapter
├── evaluation/metrics.py, harness.py   # WER/CER/names/damage/effort; `historia eval`
└── gui/review_page.py, review_model.py, glossary_panel.py, occurrences.py, manage_dialog.py
```

New dependency: `sounddevice` (ADR 0011). Nothing else.

## Increments

Each increment names the failure mode it guards against, the test that proves
it, and ends with `uv run pytest` passing and a commit. A **raw-evidence guard**
helper (`tests/support/evidence.py`) hashes every chunk, `run.json`, raw window,
run `segments.jsonl` and base file. Every review test asserts the hashes are
unchanged.

1. **Review base and correction journal** (`review/base.py`, `journal.py`,
   `fold.py`).
   - Freeze the line projection on the first correction; events `text`,
     `speaker`, `bounds`, `exclude`, `unclear`, `reviewed`, `dismiss`; revert;
     the review lock.
   - *Guards against:* a correction rewriting raw output; a re-export or new run
     moving a correction to the wrong line; two writers interleaving;
     misapplying an event whose `before` doesn't match.
   - *Tests:*
     - raw-evidence guard;
     - re-export with a different split rule, then the effective transcript is
       unchanged;
     - a mismatched `before` is reported, not applied;
     - revision *n* is rebuilt exactly after supersede and revert;
     - a torn last line is ignored and reported;
     - a second lock holder is refused;
     - a speaker change keeps the source track;
     - a speaker that isn't a participant is rejected.
2. **Split** (a line into two at a word boundary) **and bounds** (nudge, snap to
   words), with source chunk spans re-cut.
   - *Guards against:* a corrected line pointing at audio it doesn't cover.
   - *Tests:* the children's chunk spans cover exactly their bounds (property
     test with hypothesis); bounds are limited to the track's recorded span.
3. **Effective export and CLI.**
   - `effective.jsonl`, `effective.md`, `effective.json`;
   - `historia review export|history|status <session>`.
   - *Guards against:* an export that silently drops raw access or misstates its
     revision.
   - *Tests:*
     - golden files from a synthetic session;
     - every effective line carries its base line, STT segment, raw pointer and
       correction IDs;
     - excluded lines are absent and counted;
     - `transcript/segments.jsonl` and `transcript.md` are untouched.
4. **Playback core** (`playback/`).
   - Decode a span from chunks at 48 kHz (one track or mixed); the `AudioOutput`
     port; the `sounddevice` adapter; a fake output.
   - *Guards against:* playing the wrong part of the track (a misattribution
     risk during review).
   - *Tests:*
     - synthetic chunks with clicks at known samples land within 20 ms,
       including across a chunk boundary and a gap;
     - a mix contains both tracks;
     - no device gives a visible error, not a crash.
   - Manual: play a real line.
5. **Review page, part 1.**
   - Session picker; line table over 7k rows; filters; detail panel with raw
     and effective text, word chips and play; edit text, speaker, bounds,
     split, exclude, unclear, reviewed; history with revert; keyboard flow;
     reviewer name in settings.
   - *Guards against:* the UI showing an effective state that differs from the
     journal; losing corrections on restart.
   - *Tests (pytest-qt, offscreen, fake output):*
     - correct, close, reopen, and the same effective text and history appear;
     - Space plays the selected line's exact span;
     - revert creates a new revision;
     - raw-evidence guard.
6. **Glossary** (`review/glossary.py`, `glossary_panel.py`).
   - Chronicle journal; an inline "add to glossary / find others / not a name"
     strip after a text correction; a glossary panel to rename, retire, and
     mark variants ambiguous.
   - Rejected spellings ("not a name", "not this name") are recorded as
     glossary events, not session events.
   - **Durability:**
     - every event is written to the Chronicle's `glossary/glossary.jsonl`
       *and* to the per-user mirror
       `%APPDATA%\Historia\glossaries\<chronicle_id>\glossary.jsonl`;
     - opening a Chronicle reconciles both copies by union of event IDs and
       reports what was restored;
     - export to a file and import (union, with a preview).
   - *Guards against:* the glossary rewriting text by itself; characters
     becoming speakers; **losing review knowledge when a backup is restored**.
   - *Tests:*
     - Sérine → Seryn adds an entry with the variant in one flow, and no other
       line changes;
     - restart keeps the glossary;
     - the speaker selector never lists glossary entries;
     - **backup scenario**:
       1. copy the Chronicle;
       2. review and grow the glossary;
       3. restore the older copy;
       4. reopen: the glossary is restored from the mirror, with a report;
       5. transcribe the same session again (fake STT): known-variant
          suggestions appear and rejected spellings stay rejected;
     - reconciling twice adds nothing; an import preview lists the new events
       only;
     - a torn last line in one copy is repaired from the other.
7. **Suggestions and bulk correction** (`matching.py`, `suggestions.py`,
   `occurrences.py`).
   - Known-variant suggestions; the occurrence list with tick defaults (exact
     ticked, ambiguous and similar unticked); batch apply and undo; name
     cluster cards.
   - *Guards against:* bulk correction modifying unrelated speech; ambiguity
     turned into assertion.
   - *Tests* (synthetic fixtures in `tests/fixtures/review/`):
     - *sérine* the word is never suggested as Seryn;
     - *marathon* used literally stays unticked;
     - *Maratha* is ticked;
     - *Tech Tina* versus *Tech* alone;
     - English and sci-fi terms are untouched;
     - only the ticked token in each line changes;
     - batch undo restores the exact previous text;
     - dismissals survive a restart.
   - Measured on a copy of the real session (local only): cluster precision.
8. **Flags, triage queue, audit sample.**
   - Bleed pairs; low-confidence content words; very long lines; a queue with
     open counts; a random audit sample (seeded and stored, so it is
     reproducible).
   - *Guards against:* bleed or a voice that isn't a participant staying
     attributed to the wrong person unnoticed.
   - *Tests:* a synthetic bleed pair is flagged, and "mark bleed" excludes it
     from effective exports while keeping it in raw; the audit sample is stable
     across restarts and spread over speakers.
9. **Evaluation harness** (`evaluation/`, `historia eval`).
   - Metrics (WER, CER with accents kept, name precision and recall from
     alignment, speaker and bounds rates, damage rate, effort);
   - baseline report from a session's journal;
   - re-decoding the reviewed spans' windows under an experimental
     configuration;
   - results appended to `<Chronicle>/evaluation/runs.jsonl`, failures
     included.
   - *Guards against:* adopting an STT change on intuition.
   - *Tests:*
     - metric unit tests with hand-computed values;
     - a name inserted into ordinary speech lowers precision;
     - a failed experiment is still journaled;
     - a slow test with the tiny model on SAPI English fixtures.
10. **Glossary-assisted comparative run** (opt-in).
    - `historia transcribe --glossary-hotwords` writes a separate run. Its
      `run.json` records the glossary revision, the hotword string, its token
      count and any truncation, and that `initial_prompt` is unused.
    - The review page shows aligned disagreements as alternative readings.
    - *Guards against:* a glossary run replacing evidence or claiming an effect
      it didn't have.
    - *Tests:*
      - the base and its corrections are untouched by a new run;
      - truncation over 223 tokens is recorded;
      - alternative readings are never pre-selected;
      - accepting one records `origin.stt_run_id`.
11. **Export and deletion with preview** (`review/manage.py`,
    `manage_dialog.py`).
    - Zip export (effective, raw, review records, audio) with a file list.
    - Delete derived artifacts, a run that isn't the base, or a session. Each
      shows a preview, requires typing the title for evidence, and is logged in
      `deletions.jsonl` (no content).
    - *Guards against:* deleting more than previewed; deleting the base run out
      from under corrections.
    - *Tests:*
      - execution refuses if the file listing changed after the preview;
      - the base run can't be deleted while corrections exist;
      - only the previewed files are gone;
      - the log holds counts and no text.
12. **Deleting one participant from a session** (the one sanctioned rewrite;
    last because it is the most dangerous).
    - *Guards against:* destroying other participants' evidence.
    - *Tests:*
      - every other participant's chunks, raw windows and segment records are
        byte-identical afterwards;
      - the redacted run is marked;
      - a crash midway leaves a state that resumes or reports and never
        half-deletes silently (fault injection, as in Phase 1).
13. **Documentation and a dry run on the real session.**
    - Operator guide (review, glossary, export, deletion), `architecture.md`
      layout, CLAUDE.md project state, ADRs moved to Accepted.
    - Open a *copy* of the real session in the app, play lines, correct a few
      names, restart, and export. Report timings and anything that breaks.
14. **Human checkpoint.** Reviewers correct the real Phase 1 session(s): name
    clusters, flags, the audit sample. Then:
    - `historia eval` reports the baseline;
    - the first experiments (hotwords comparative run, `large-v3-turbo`) are
      measured against the reviewed gold, and their results decide ADR 0010's
      open question.

## Verification

- `uv run pytest`, `uv run pytest -m slow`, `npm test --prefix sidecar`: exact
  counts reported per increment.
- The raw-evidence guard passes in every review, glossary, suggestion and export
  test.
- Manual, by the developer: the increment 13 dry run on a copy of the real
  session.
- Exit criteria (roadmap):
  - real sessions are corrected for names and speakers;
  - re-exports reflect the corrections;
  - raw segments are intact and linked (hash check plus links in
    `effective.jsonl`);
  - the glossary was built from the correction flow (every variant's `origin`
    points at a correction or batch);
  - the glossary survives restoring an earlier backup and is reused when the
    same session is transcribed again.

## Out of scope (see the design study §6)

- LLM suggestions (Phase 3 or later); forced alignment; in-track diarization.
- Rebasing corrections onto a new run; a SQLite index; waveform editing;
  playback speed control.
- Typographic normalization; making any STT glossary use the default before the
  harness shows a gain.

## Implementation status (2026-11-22)

Branch `phase-2`. Each increment was committed with its tests passing.

| # | Increment | Status | Main tests |
|---|---|---|---|
| 1 | Review base, journal, fold | done | `tests/review/test_session.py` |
| 2–3 | Split, bounds, effective export, `historia review` | done | `tests/review/test_effective.py` (incl. a property test of chunk spans) |
| 4 | Playback | done | `tests/playback/test_playback.py` (+ a real-device tone test, `-m slow`) |
| 5 | Review tab | done | `tests/gui/test_review_page.py` |
| 6 | Durable glossary | done | `tests/review/test_glossary.py`, backup scenario in `test_suggestions.py` and `tests/gui/test_review_glossary.py` |
| 7 | Suggestions, bulk correction, name cards | done | `tests/review/test_suggestions.py` |
| 8 | Flags, audit sample | done | `tests/review/test_flags.py` |
| 9 | Evaluation harness | done | `tests/evaluation/` (+ a tiny-Whisper experiment, `-m slow`) |
| 10 | Glossary comparison run, alternative readings | done, then removed from the window and the command line at the checkpoint (ADR 0013) | `tests/review/test_comparison.py` |
| 11 | Export and deletion with preview | done | `tests/review/test_manage.py` |
| 12 | Deleting one participant | done | `tests/review/test_delete_participant.py` (incl. crash and resume) |
| 13 | Docs and dry run | done | see below |
| 13b | Revision after the first real review: sentences and nouns | done | see "Revision after the first real review" |
| 14 | Human checkpoint | done (2026-11-25) | see "Checkpoint outcome" |

Deviations from the plan, all found by tests:
- **Name-like spellings.** A capitalized word at the start of a line also counts
  as name-like if that spelling never appears in lowercase. Whisper capitalizes
  every line start, so names that only open lines were invisible before.
- **Lowercase matches.** A lowercase occurrence of a capitalized variant (*la
  sérine* for *Sérine*) is always ambiguous and never ticked. The "ordinary
  word" mark is proposed only for a misheard form that is itself lowercase.
- **Glossary order.** Glossary events carry a Lamport number. Events written
  together share a timestamp, so time order alone could fold a variant before
  its entry.
- **Phase 1 bug fixed.** `append_jsonl` appended straight onto a torn last line,
  so the first record written after a crash (for example by recovery) merged
  into it and was lost.
- **Keyboard handling.** Keys in the Review tab use an event filter instead of
  `QShortcut`, which needs an active window.
- **No `historia manage` CLI.** Export and deletion are GUI-only (Sessions tab
  → Manage…); the library (`review.manage`) is tested directly.

### Dry run on a copy of the real session (local, read-only on the original)

The whole loop ran on a scratchpad copy of the 2026-11-21 session:
- **Opening:** 7,103 lines open in 0.26 s; filtering takes 0.03 s.
- **Playback:** a line starts playing in 44 ms (one track) or 143 ms (mixed).
- **Name cards:** clustering takes 0.6 s. The top card (93 tokens, 10
  spellings) wrote 11 corrections and a glossary entry with 8 variants in 0.6 s.
- **Triage:** flags take 0.16 s and mark 493 lines (482 uncertain-word lines,
  10 bleed lines, 2 long lines). The audit sample has 100 lines over all 5
  speakers.
- **Export:** the corrected transcript has 7,103 lines, each with its chunk
  spans.
- **Restart:** same revision, no conflicts.
- **Evidence:** every evidence file (audio, STT runs, raw transcript, manifest,
  audit log) is byte-identical before and after.

### Revision after the first real review (2026-11-22)

The user opened the Review tab on the real session and found it unusable:
- every line was listed as needing review: 7,103 lines is infeasible;
- uncorrected lines showed the same sentence twice, as if a correction were
  suggested, with words coloured by confidence that read as random flags;
- lines were pause fragments that cut sentences, so a single word did not show
  what the speaker meant;
- "qu'on" displayed as `qu&#x27;on`.

The user set the goal: proper sentences, and proper nouns. The review is not a
re-transcription; later skills can read past a few wrong words but cannot
reconstruct a name they never heard (*Bielda* → Bielna, *tetsuwirm* →
tatzlwyrm, *vous guip* → Vugim). Changes:

| Change | Decision | Main tests |
|---|---|---|
| Lines follow sentences (punctuation, 3 s pauses, fragments joined, 20 s cap) | ADR 0012 | `tests/transcription/test_export.py` |
| Noun pass: unknown words (wordfreq) are candidates even once; frequent capitalized words are not; stricter pre-ticks | ADR 0010 amendment | `tests/review/test_nouns.py`, `test_suggestions.py` |
| A name heard as two words is replaced as a whole; similar two-word readings offered unticked | ADR 0010 amendment | `tests/review/test_nouns.py`, `tests/gui/test_review_glossary.py` |
| Review tab: "Check names (N)" leads; ◆ marks and orange highlights for unchecked names; no lines-reviewed counter; original shown, as plain text, only once corrected | — | `tests/gui/test_review_page.py` |
| Flags: bleed only (no confidence, no long-line flags) | — | `tests/review/test_flags.py` |

Measured on the scratchpad copy:
- **Lines:** 4,036 lines (was 7,103), built in 0.3 s. Median 2.1 s, longest
  21 s, 434 one-word lines (mostly interjections).
- **Name cards:** 189 cards (683 occurrences), computed in 1.2 s. The window
  opens the session in about 2 s. 576 lines contain an unchecked name.
- The real session has no review base yet, so its review starts on sentence
  lines. A session that already has a base keeps its frozen lines (ADR 0009).

The earlier "Not verified" item about default ticks is addressed: a card now
pre-ticks a spelling only if it is close to the name.

### Not verified
- The Review tab on a real display. GUI tests run offscreen, and offscreen
  renders were checked against the copy of the real session; no one has clicked
  through the revised tab yet.
- Playing real speech aloud: only a synthetic tone was played on this
  machine's output device.
- The precision of the new default ticks and of two-word span fitting on real
  cards; the checkpoint will show how often reviewers untick or retype.
- The sentence-line thresholds (3 s pause, 12 s fragment gap, 20 s cap) and the
  wordfreq threshold (Zipf 1.5) were set from the real session's counts and its
  first five minutes, not against reviewed text.
- Any accuracy benefit of other models or per-region decoding. (Glossary hints were
  measured at the checkpoint and rejected, ADR 0013.)

## Checkpoint outcome (2026-11-25)

The user reviewed the real session (*Kingmaker*, 2026-11-21): names, the audit sample,
and a listening sample of 160 lines. They declared that listening the final human
tagging.

| Exit criterion | Evidence |
|---|---|
| Real sessions corrected for names and speakers | 439 of 4,036 lines have corrected text (500 text corrections in the journal: 375 from name cards, 125 by hand), 9 more are only marked unclear and 2 only excluded (450 lines changed in all). **No speaker was changed**, so that path is only covered by tests. 3 name cards are still open. |
| Re-exports reflect the corrections | Exported in the real Chronicle at revision 888 (2026-11-25): all 4,034 exported lines match the review, and only the three `effective.*` files were added. Its "lines corrected" count (448) includes the 9 lines only marked unclear. The export is a projection: export again after any further correction. |
| Raw segments intact and linked | Every exported line links to its raw source; every file that existed before the export is unchanged (checksums); `historia verify` passes. |
| Glossary built from the correction flow | 40 live entries. All 135 recorded variants have an origin: 127 from name cards, 8 from line corrections. |
| Glossary survives a restored backup and is reused | Automated tests only; not exercised on the real Chronicle. |

**Baseline** (572 checked or corrected lines, which over-represent name errors): WER
8.2 %, CER 3.9 %. Audit sample (90 lines, the unbiased figure): WER 8.5 %, CER 5.3 %.

**Open question of ADR 0010, settled:** transcription is never hinted with names, and
names are fixed in review (ADR 0013; method, scores and rejected alternatives in
`docs/plans/phase-2-hint-evaluation.md`). Names heard as ordinary words are the main
name error left.

**Not done:**
- `large-v3-turbo` was not measured: it needs a 1.6 GB download that was not approved.
- The decision was not confirmed on a second session, because nothing changed.

**Kept outside the repository:** the hinted runs, in
`Documents/Historia Evaluation/phase-2-hint-runs` on the user's PC (its README has the
command; recomputing from there gave byte-identical scores). It holds the session's
transcript but no audio. Historia's deletion workflow does not know this folder: if a
participant's data is deleted, it must be deleted there by hand.
