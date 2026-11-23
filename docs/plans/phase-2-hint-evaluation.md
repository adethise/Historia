# Glossary hints: evaluation protocol (Phase 2 checkpoint)

Status: fixed on 2026-11-23, **before** any result of the runs below was seen.
Amended the same day, still before any result: a third run (C) with a longer
list chosen by the user, and the names it brings into the score.
Code: `src/historia/evaluation/hints.py` (rules and scores, tested in
`tests/evaluation/test_hints.py`), `scripts/hint_evaluation.py` (draw and score).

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

## Observations after the runs (2026-11-23, before any listening score)

The hinted runs lost far more speech than expected: aligned against the original,
13 % of words deleted (A), 25 % (B) and 38 % (C). The loss did not grow with the
hint length (C's 50 tokens lost more than B's 120). It was debugged on the
assumption of a bug, before any score was computed. Scripts and outputs stay
outside the repository; no transcript text is quoted here.

**Historia drops nothing.**
- The window rule was replayed from the raw responses of all five runs. The
  replay matches `segments.jsonl` exactly.
- Every discarded segment was decoded again by the next window. There are no gaps
  between windows.
- Language detection, settings and the hint text are as recorded. The hint
  reaches the decoder intact.

**faster-whisper skips nothing silently, and no length limit cuts the output.**
- No chunk met the no-speech skip.
- Prompt plus output stayed well under the token limit (at most 348 of 448).

**Where the speech goes.**
- With voice detection, each decoding chunk is about 30 s of speech glued
  together. One chunk can span several minutes of the track.
- With a hint, many chunks come back without the paired timestamps that split a
  chunk into segments. Whole session: O 40 of 685 chunks, A 80 of 676, B 364 of
  722, C 294 of 666.
- Such a chunk holds one short thing: a phrase, a stock credit, or a
  continuation of the hint list itself. The decoder then moves on by the whole
  chunk, the same rule as OpenAI's reference implementation. The rest of the
  chunk's speech is never decoded.
- The original words in those chunks have a median confidence of 0.99: clear
  speech, not silence.
- The printed list is one form of this failure, the most frequent in C (176
  chunks in 124 mostly separate episodes). Credits dominate in B.

**Reproduced outside Historia.**
- One window replayed directly through faster-whisper gives C's saved tokens
  exactly, twice.
- The same audio and chunks give 305 words with no hint, 304 with A, 119 with B
  and 57 with C.
- A 123 s excerpt (one 30 s glued chunk) is enough to reproduce it.
- Without voice detection, the same excerpt keeps its words with the hint. Gluing
  is part of the amplification.

**Controlled variants** (5 windows, C's window boundaries, each run twice; words
kept relative to no hint):

| Hint | Words | Chunks without timestamps |
|---|---|---|
| none | 100 % | 2 / 26 |
| A (4 names) | 95 % | 2 / 26 |
| B (glossary) | 73 % | 12 / 27 |
| C (16 names) | 67 % | 13 / 26 |
| C shuffled (3 orders) | 63–71 % | 9–13 / 26 |
| C joined with commas | 91 % | 4 / 26 |
| C mixed with ordinary French words | 75 % | 12 / 27 |
| C without the four characters | 50 % | 17 / 26 |
| B restricted to C's names | 68 % | 12 / 26 |
| C written as a sentence (extra) | 68 % | 12 / 26 |

- **Order:** reordering the same 16 names moves the result as much as switching
  between B and C. The whole-session order (C worse than B) is therefore not a
  property of list length or composition, but of which chunks happen to flip.
- **Mixing in ordinary words or writing a sentence does not help.** Commas helped
  on these 5 windows. That is a new question, not something the protocol tests.
- **Reproducibility:** hinted decodes that fall back to sampling (temperature > 0)
  are not exactly reproducible. 6 of 55 hinted window decodes differed on rerun;
  none without a hint did.

**Consequences for this protocol.**
- The runs are valid measurements of hinted transcription; none is discarded.
- The decision rule is unchanged. Direct hinting already fails it (fake credits).
- "Taking names" (NA, NB, NC) can only take names from the speech a hinted run
  still transcribed. The listening sample measures that as planned.
