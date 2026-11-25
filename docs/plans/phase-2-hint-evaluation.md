# Glossary hints: evaluation protocol (Phase 2 checkpoint)

Status: **closed on 2026-11-25** (see "Result and decision"). The protocol was fixed
on 2026-11-23, **before** any result of the runs below was seen.
Amended the same day, still before any result: a third run (C) with a longer
list chosen by the user, and the names it brings into the score.
Code: `src/historia/evaluation/hints.py` (rules and scores, tested in
`tests/evaluation/test_hints.py`), `scripts/hint_evaluation.py` (recomputes the
scores). The options that made the runs (`historia transcribe --hotwords` and
`--glossary-hotwords`), the draw, and the Review tab's Verification sample filter
were removed when the protocol closed. Commit 328fcf6 is the last one with them.

## Why this protocol

A first round of experiments (2026-11-23) re-transcribed only the 449 lines the
reviewer had corrected or confirmed, as isolated 20 s clips, and scored them
against the reviewer's corrections. An outside review pointed out, and the data
confirmed, that this cannot choose a method:

- **The reference was not checked by listening.** Disputed cases ("ce corne" →
  Skorn) were judged by reading.
- **It was partly circular.** Most names were corrected with name cards, which
  group spellings by sound, and the name-taking simulation used the same sound
  comparison.
- **It covered only corrected or confirmed lines** (449 of 4,036). Wrong names
  in the other 3,587 lines were never counted. The random audit sample holds only
  16 names, too few to measure names.
- **Clips are not real transcription.** Without the surrounding conversation,
  even an unhinted re-transcription went from 8.5 % to 18.8 % wrong words.
- **The glossary was built from the same session** (leakage). The four
  characters' names are known before any session, so they leak much less.
- **Two questions were mixed.** One is whether the hinted run can be used
  directly (method A or B). The other is whether to take only names from it
  (methods NA and NB). Compared like-for-like on the four characters, names taken
  from the full-glossary run and from the four-name run were close (178 against
  169 of 235).

What the first round does support:
- The full glossary must not hint the first transcription: 11 of 449 lines
  became subtitle credits ("Sous-titres par Anastasiya").
- A four-name hint fixes those names: 10 → 184 of 235.

## Methods compared

For every line of the review base:

| Method | Text |
|---|---|
| O | the original transcript line |
| A | the whole-session run hinted with the four characters: Anastasiya, Séphyshana, Skorn, Vugim |
| B | the whole-session run hinted with the full glossary |
| C | the whole-session run hinted with 16 names chosen by the user: the four characters and recurring NPCs and places (Anastasiya, Séphyshana, Vugim, Skorn, Valespérance, Aube d'Or, Valérie, Tristian, Régongar, Octavia, Linzi, Amiri, Harrim, Jaethal, Jubilost, Nok-Nok) |
| NA, NB, NC | O, with only the names taken from A, B or C |
| P | control: a whole-session run with the same settings and **no hint** (no names are taken from it) |

- **How runs are made.** A, B and C are whole-session comparison runs made
  exactly like a transcription (`historia transcribe --hotwords …` for A and C,
  `--glossary-hotwords` for B).
  - **Only the hint may differ.** A run counts only if its settings equal the
    transcript run's, except for the hint. Model, beam, voice detection, windows
    and language detection must all match.
  - **The first attempt broke this rule.** It forced French while the transcript
    run detected the language automatically (Historia's default). In the
    French-forced runs, 11 % (A) and 21 % (B) of lines came out empty. Those runs
    were excluded and redone with automatic detection. Their scores were never
    computed.
  - **The redone runs still lose speech.** Words of the original absent from
    the hinted run: A 5 %, B 10 %, C 15 %. That is not a score, but it showed
    that the protocol lacked a control. Run P (no hint, same settings) separates
    the effect of the hint from that of transcribing again. It was added before
    any score was computed.
  - **How P is read.** O against P measures rerun noise. A, B or C against P
    measures the hint alone. The decision rule still compares against O, because
    O is the transcript reviewers actually get. The report shows both. Each run's words are assigned to lines by track and
  timestamp midpoint.
- **Taking names (fixed rule).**
  - The words of O and of the hinted run are aligned. Inside each changed block, a
    scored name written by the hinted run replaces the one- or two-word span of O
    that sounds most like it.
  - **Scored names** are the glossary's names plus every name of a hint list.
    Octavia and Amiri are not in the glossary yet. Spellings are compared
    ignoring case and accents, so "Régongar" is the glossary's "Regongar".
  - Two conditions apply: similarity ≥ 0.6, and the heard span is at least 0.6 ×
    the name's length. So "lui" can never become "Blingui".
  - Nothing else in the line changes.

## The listening sample

The sample is drawn from **all** base lines, by seeded random sampling. The seed
and the stratum sizes are stored with the sample.

| Stratum | Definition | Drawn |
|---|---|---|
| risky | the methods disagree on names, and NA, NB or NC replaced ordinary lowercase French words with a name ("ce corne", "ces filles-là") | 40 |
| other | the methods disagree on names, otherwise | 70 |
| control | every method writes the same names (usually none) | 50 |

- The lines are shuffled together and shown in the Review tab under **Show →
  Verification sample** (◇).
- The reviewer sees the current text only. They never see what any hinted method
  wrote, because those runs exist only in the evaluation copy.
- The reviewer listens, fixes the text, then presses **R** (✓). If they can't
  tell, they press **U**.
- A line counts as checked when every part of it is ✓ and none is unclear.
- Lines already marked ✓ in the earlier review count as checked.

## Scores (fixed)

For each method, against the checked lines:

- **Names right and names wrong.** Glossary names, counted per line and compared
  with the reviewer's text. These are given per stratum, and weighted up to the
  whole session by each stratum's population.
- **Risky lines given a wrong name.**
- **Ordinary words.** The word error rate on control lines.
- **Fake credits.** Lines containing stock subtitle phrases, counted over the whole
  session. This needs no listening.
- **GPU time.** For each hinted run.

## Decision rule (fixed)

1. **A short list becomes the transcription setting** if A or C passes all three
   tests against O:
   - its control-line word error rate is no more than 1 point higher;
   - it adds no fake credit lines;
   - it gets more names right.

   If both pass, more names right (session estimate) wins; on a tie, A, the
   shorter list.
2. **Otherwise, names taken from a hinted run become review suggestions** if NA,
   NB or NC writes wrong names in at most 2 % of the names it writes (session
   estimate).
   - Each suggested change is ticked line by line, never accepted in bulk.
   - Among those: more names right wins; on a tie, fewer wrong names.
3. **Otherwise nothing changes.** The glossary and the name cards stay as they are.

Whatever wins is then confirmed on the next real session, which the glossary has
not seen, before it becomes a default.

## Observations on the runs (corrected on 2026-11-25)

The hinted runs lost far more speech than expected. Aligned against the original,
13 % of words were deleted (A), 25 % (B) and 38 % (C). This was debugged on the
assumption of a bug. No transcript text is quoted here.

A first version of this section (commit 328fcf6) overstated the mechanism. It was
re-measured with the decoder's untrimmed output on 20 windows drawn at random.
"What was wrong" below lists the corrections.

**Historia is not the cause.**
- The window rule was replayed from the raw responses of all five runs. It matches
  `segments.jsonl` exactly, every discarded segment is decoded again by the next
  window, and there are no gaps between windows.
- Replaying one window straight through faster-whisper gives C's saved tokens
  exactly. The same audio gives 305 words with no hint, 304 with A, 119 with B and
  57 with C.
- In the 20 traced windows, no block was skipped by the no-speech rule, and no
  output came near the token limit (longest 310 of 448 tokens, prompt included).

**Where the speech goes.** Voice detection glues speech into blocks of up to 30 s.
With a hint, some blocks come back as a subtitle credit, the hint list itself, or
one short phrase. The decoder then moves on past the block, so the rest of its
speech is never transcribed. On the 20 random windows (45 min of speech):

| Run | Words (no hint: 7,383) | Blocks replaced this way | Speech in those blocks |
|---|---|---|---|
| A | 6,788 (−8 %) | 4 of 107 | 1.5 of 45 min |
| B | 5,640 (−24 %) | 36 of 117 | 10.9 of 45 min |
| C | 4,882 (−34 %) | 42 of 106 | 18.6 of 45 min |

- At the no-hint speech rate, replaced blocks account for practically all of C's
  loss and about 90 % of B's.
- They account for under half of A's. The rest of A's loss is in blocks that look
  normal but hold about 4 % fewer words. Its cause was **not found**.
- C prints its list in 31 blocks and B in 5; B more often writes credits (19
  against 10) or a short phrase.

**Why C loses more than B is not established.** C lost more than B in only 13 of
the 20 random windows. A controlled comparison on 5 windows (3 of them picked
*because* C failed there, so the percentages are not representative) showed that
the form of the hint matters a lot:

| Hint (words kept relative to no hint) | 5 windows |
|---|---|
| A (4 names) | 95 % |
| C joined with commas | 91 % |
| C mixed with ordinary French words | 75 % |
| B (glossary) | 73 % |
| C in three other orders | 63–71 % |
| B restricted to C's names | 68 % |
| C written as a sentence | 68 % |
| C (16 names) | 67 % |
| C without the four characters | 50 % |

Hinted decodes are also not always reproducible: 6 of 55 differed on a rerun, when
the decoder fell back to random sampling. None without a hint did.

**What was wrong in the first version:**
- It counted every block without paired timestamps as a failure (364 for B). The
  count came from trimmed tokens, and most of B's such blocks are full
  transcriptions without timestamps.
- It said each such block holds "one short thing", and it implied that this
  explained A as well.
- It said the order of B and C has nothing to do with the list's composition. The
  table above contradicts that.
- It said the excerpt without voice detection "keeps its words". The word count
  matched, but one stretch was an invented loop, so gluing as an amplifier is
  plausible, not shown.
- It attributed the decoder's advance rule to OpenAI's reference code, which was
  not checked.

## Result and decision (2026-11-25)

**The listening review.** 155 of the 160 lines were scored (40 risky, 65 other, 50
control). Two were marked "can't tell" and three were left unmarked; those three
hold one name in NA's text, too few to change the result. One of the 155 marks
dates from before the draw. The reviewer's text is final and was not adjusted.

The reference holds 66 names in those lines. The session columns weight each stratum
by its size. Rows O to NC are the methods of the protocol.

| Method | Names right (of 66) | Wrong names | Session: right (of 593) | Session: wrong share of names written | Control-line WER | Lines with a fake credit |
|---|---|---|---|---|---|---|
| O (transcript as made) | 11 | 0 | 153 | 0 % | 6.7 % | 0 |
| A (4 names) | 43 | 7 | 404 | 12.5 % | 20.2 % | 12 |
| B (glossary) | 44 | 22 | 426 | 24.4 % | 23.6 % | 38 |
| C (16 names) | 22 | 179 | 248 | 84.1 % | 47.8 % | 18 |
| NA (names from A) | 37 | 2 | 351 | 2.7 % | 6.7 % | 0 |
| NB (names from B) | 45 | 8 | 437 | 8.3 % | 6.7 % | 0 |
| NC (names from C) | 23 | 34 | 247 | 40.4 % | 6.7 % | 0 |
| P (control, no hint) | 11 | 0 | 153 | 0 % | 6.7 % | 0 |

**Decision, by the fixed rule: rule 3, nothing changes.**
- Rule 1: A and C fail on control-line word errors and on fake credits.
- Rule 2: NA, NB and NC are all above 2 % wrong names.
- **Historia's transcription is never hinted with names.** Names are fixed in
  review, with the glossary, the name cards and bulk correction (ADR 0013).

**How firm this is.**
- A and C hinting the transcription: firm, on every test.
- NB and NC: firm, far above the limit.
- **NA is close.** It wrote two wrong names among 39, and the limit would have been
  met with one. Both are the same substitution: Skorn written over the same
  two-word French phrase, which the reviewer listened to and left. The sample is
  too small to settle a 2 % limit (two of 39 is compatible with up to about 15 %).
  The rule was fixed in advance, so it decides. The result means "not shown to be
  safe", not "shown to be unsafe".

**What the chosen method achieves** (measured afterwards, not part of the rule). On
the same lines, the transcript as corrected *before* the listening review (name
cards and manual fixes) had 45 of 66 names right and none wrong: session estimate
460 of 593 (78 %), against 153 (26 %) for the raw transcript.
- The reviewer started from that text, so it is favoured.
- All 21 names the listening added had been heard as ordinary French words, mostly
  for Skorn and Vugim. Name cards look for unusual spellings, so they cannot show
  these: finding them takes listening, or a suggestion from another source.
- Taking A's names as ticked suggestions on top would have added 9 names and 2
  wrong ones in the sample (estimate: 44 right, 10 wrong in the session).

## Alternatives, and what would reopen them

| Alternative | Why not now | What would reopen it |
|---|---|---|
| Hint the transcription with a short list (A) | Loses 8–13 % of words, writes fake credits; rule 1 fails | A different model or engine whose hints do not drop speech |
| Hint with the glossary or a long list (B, C) | Loses 24–38 % of words | Same |
| Names from a hinted run, ticked line by line (NA) | 2.7 % wrong, limit 2 %; costs an extra 16-minute run and a new review surface | A new, larger listening sample drawn on a session the glossary has not seen, with the rule fixed in advance |
| Names from B or C (NB, NC) | 8 % and 40 % wrong | Same |
| Hint formatting (commas) | Seen on 5 chosen windows only, untested elsewhere | Its own protocol; it would also have to keep NA's accuracy |
| Another model (large-v3-turbo) | **Not run**: needs a 1.6 GB download that was not approved | Approve the download, then compare whole-session runs scored on the checked lines |
| `initial_prompt` | Reaches only the first 30 s of each window | A faster-whisper change in prompt handling |
| Re-decoding short spans around unsure names | Clips are not representative of real transcription (unhinted WER rose from 8.5 % to 18.8 %) | A method that keeps the surrounding conversation |
