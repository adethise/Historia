# Phase 2 design study — trustworthy, correctable transcripts

- Date: 2026-11-22
- Status: approved 2026-11-22. The user added: the corrected transcript is the
  reference for later extraction (keeping the Phase 1 output is optional), and
  glossary knowledge must survive restoring an earlier backup (ADR 0010).
- Decisions recorded in: ADR 0009 (review overlay), ADR 0010 (glossary and
  suggestions), ADR 0011 (playback). Implementation order: `phase-2.md`.

This study asks how Historia's transcripts can be made as accurate, trustworthy
and cheap to correct as possible, then picks what Phase 2 builds. It is based on
the repository at `fade9d8`, the installed libraries, the first real session
(Kingmaker, 2026-11-21), and a pilot run on that session's audio. No real speech
is quoted here: real transcripts never enter the repository. Real names from the
session are replaced by letters (name A, name B, …).

---

## 1. What exists, and the constraints it sets

**Capture (binding, unchanged).** Each consenting participant has their own
tracks of 30-second Ogg Opus chunks, passed through without re-encoding and placed
on one 48 kHz session timeline (ADR 0004). Chunks are immutable and checksummed.
Speaker attribution is structural: a line's speaker is the owner of the track it
was heard on. It is never diarized.

**Transcription.** faster-whisper 1.2.1 / CTranslate2 4.9, `large-v3`, float16,
beam 5, VAD on, word timestamps, `condition_on_previous_text=False`, language auto
(ADRs 0005, 0007). Each track is decoded in 10-minute windows with a 30-second
overlap. Every attempt is a new run in `stt/<run>/`:

- `run.json` records settings, inputs and checksums, status and timing;
- `raw/<track>-wNNN.json` holds each window's complete response, written first;
- `segments.jsonl` holds the normalized segments, each with a stable ID
  (`uuid5(run, track, window, index)`), words with probabilities, and exact
  chunk sample spans.

**Transcript projection.** `transcript/segments.jsonl` and `transcript.md` are
rebuilt from one run (`historia export`). Lines are split wherever a segment's
words pause for at least 1.5 s (ADR 0008). Each line keeps `stt_segment_id`, the
raw pointer, and its sub-spans of the source chunks. Line IDs depend on the
splitting rule: when ADR 0008 changed the rule, every split line got a new ID.

**GUI.** PySide6-Essentials 6.12, Qt Widgets: a Chronicle picker, a Record tab and
a Sessions tab. Blocking work runs on a thread pool, and transcription runs in a
separate `historia transcribe` process. Modal dialogs go through `AppServices`,
so tests can answer them.

**Storage conventions.** Evidence is written with `write_new_file` (temp file,
fsync, exclusive rename, never overwritten). Snapshots use `replace_file`.
Journals are append-only, fsynced JSONL whose readers tolerate a torn last line.
Locks are OS file locks (`SessionLock`).

**Constraints Phase 2 inherits**
- Raw audio, raw STT responses and run segments are never rewritten. The single
  exception, deletion at the group's request, is explicit, previewed and audited
  (§9).
- Corrections are additive records that point at source spans. Every effective
  line must lead back to its audio.
- Identity uses stable IDs. Display names are snapshots. A speaker is a
  *participant* (a person with a Discord ID), never a character.
- Recording never depends on anything Phase 2 adds.
- The development machine has an RTX 4090. Operators may have no GPU.
- **Library facts checked on this machine:**
  - PySide6-Essentials has **no QtMultimedia** (it ships in PySide6-Addons).
  - faster-whisper offers `initial_prompt`, `hotwords`, `prefix` and
    `clip_timestamps`.
  - There is no French text-to-speech voice: only en-US David, Mark and Zira.
  - `sqlite3` is in the standard library. No fuzzy-matching or WER library is
    installed.

## 2. Evidence: where the errors actually are

Measured read-only on the real session: 7,103 lines and 45,944 words, all
detected as French.

| Measurement | Result | What it means |
|---|---|---|
| Words with probability < 0.5 | 8.3% | Mostly short function words (*c'*, *je*, *il*, *et*, *ah*, *bah*) in crosstalk and fragments, not content errors. |
| Lines with a low-probability (< 0.3) word longer than 3 letters | 456 (6.4%) | A manageable triage queue. |
| Spellings of one recurring name (name A) | **24 forms, 76 tokens** | The dominant error is the *same* name spelled many ways. |
| Spellings of name B / C / D | 18 / 9 / 10 forms | The same pattern. |
| Median word probability of those name tokens | **0.68–0.85**; only 10–15% are below 0.5 | Whisper is *confidently* wrong on names. **Confidence flagging misses most name errors.** |
| Names heard as ordinary words | seen in the pilot, e.g. a name turned into a three-word French phrase, or into the word *Discord* (also said legitimately at this table) | Name errors are not always capitalized, and some name-like words are legitimate. |
| Lines overlapping another speaker | 41% | Overlap is normal and must stay visible. |
| Near-duplicate overlapping lines on two tracks (microphone bleed) | 8 of 1,985 overlapping pairs | Bleed is real but rare. |
| Median line length | 1.4 s | Line-by-line review of a whole session is too slow; triage is required. |
| Time to load and parse all lines | 0.08 s | A database is not needed for speed. |

ADR 0008 already showed that VAD tuning gave no clear gain and that word timing at
VAD seams is imprecise: a word next to a pause can end up on the wrong line.

### Pilot: re-transcribing real spans with and without a glossary

*Setup.*
- 70 lines containing name variants and 70 random control lines with no
  name-like token.
- Each line's span ±0.5 s was re-decoded under three conditions: plain; a
  9-name glossary as `initial_prompt`; the same glossary as `hotwords`.
- The canonical spellings are the developer's guesses, not ground truth, and no
  one listened to the audio. The pilot measures **behaviour**, not accuracy.
- Results, kept outside the repository because they contain speech:
  `<Kingmaker>/evaluation/2026-11-22-glossary-prompt-pilot/`.

| | plain | initial_prompt | hotwords |
|---|---|---|---|
| Glossary-spelled name tokens in the 70 name lines (original run: 47) | 34 | 53 | 64 |
| Control lines whose text changed (vs plain) | — | 27 / 70 | 38 / 70 |
| Control lines that gained a glossary name | 1 | 5 | 4 |
| Stock subtitle hallucinations ("Sous-titrage …") | 0 | 0 | **2** |
| Mean word distance of the plain retry from the original line (names / controls) | 0.75 / 0.41 | | |

*Observations.*
1. The glossary does pull names toward canonical spellings. Several changes
   sound plausible (a two-word name rendered as one English word became the
   name). Others cannot be judged without listening.
2. Some "gained a name" changes on control lines came from the ±0.5 s padding
   reaching a neighbouring line that contained the name. Others turned an
   ordinary phrase into a name. That could be a correct repair or a confident
   invention; the pilot cannot tell which.
3. `hotwords` caused two classic Whisper hallucinations on short clips.
4. **Short-span re-decoding is unstable.** Even the plain retry differs a lot
   from the original. The padding recovers words lost at line edges, and short
   ambiguous clips come back as entirely different sentences.
5. **Library fact, from reading `faster_whisper/transcribe.py`:**
   - With `condition_on_previous_text=False` (our setting), the prompt is reset
     after every 30-second decoding chunk. So `initial_prompt` affects **only
     the first ~30 s** of each `transcribe()` call: about 5% of a 10-minute
     window.
   - `hotwords` is re-sent with every chunk but **silently truncated to 223
     tokens**.

   A run that recorded "glossary prompt: yes" would have been telling the truth
   about its configuration and lying about its effect.

**Conclusion.** Feeding the glossary into STT changes outputs substantially, in
both directions. It must be measured against human-verified text before it is
trusted. Today no such text exists: Phase 2's review produces it.

---

## 3. First exploration: candidate techniques

Each candidate covers: the problem it addresses (P), how it would work (H), the
benefit (B), its assumptions and limits (A), the new errors it could introduce
(E), its cost (C), and how to validate it (V).

### Recognition: improving the first transcript

**T1. Audio preprocessing (loudness normalization, denoising, band-pass).**
- P: quiet or noisy microphones.
- H: filter the decoded 16 kHz audio before Whisper.
- B: possibly fewer misses on quiet speakers.
- A: Discord already applies noise suppression and Opus coding, and Whisper was
  trained on noisy audio.
- E: denoisers remove consonants and add artefacts, and Whisper hallucinates on
  processed silence.
- C: low for loudness normalization; a model dependency for denoising.
- V: WER and name accuracy per speaker on a gold set, with and without.

**T2. More VAD tuning.**
- P: missed short bursts; time spent on silence.
- H: change the threshold and padding.
- B: unclear.
- A/E: ADR 0008 already tried three thresholds and two silence lengths with no
  clear gain, and more line time fell on silence.
- C: low.
- V: coverage of energy-detected speech plus WER.

**T3. Decoding each speech region separately** (`clip_timestamps` or one call per
VAD region of up to 30 s).
- P: word timing at VAD seams (ADR 0008); `initial_prompt` reaching only the
  first 30 s.
- H: segment by VAD first, then decode each region with the same settings (and
  a prompt).
- B: exact region boundaries; the prompt applies everywhere.
- A: regions keep enough context.
- E: less context per decode (the pilot shows short clips are unstable), and
  more calls.
- C: medium; changes the run format.
- V: line-boundary error against reviewer-corrected bounds, and WER.

**T4. Other decoding parameters** (beam > 5, `patience`, temperature fallback,
`best_of`).
- P: residual misrecognitions.
- B: marginal in the literature.
- E: slower; fallback temperatures add variability.
- C: low code, high GPU time.
- V: WER on gold.

**T5. A different model** (`large-v3-turbo`, a French fine-tune converted to
CTranslate2).
- P: French accuracy and speed.
- B: possibly large.
- A: the model exists in CTranslate2 format and its licence allows use.
- E: new failure modes; fine-tunes often lose punctuation or English handling.
- C: low code, a large download.
- V: the same gold-set comparison, *including regressions on lines reviewers
  marked correct*.

**T6. Forcing `language="fr"`.**
- P: misdetected windows.
- B: small: every window of the real session was already detected as French
  (p ≈ 0.998).
- E: English game terms may be written in French spellings.
- C: trivial.
- V: count English terms on gold.

**T7. Glossary as `initial_prompt`.**
- P: names.
- H: the Chronicle glossary as a comma-separated prompt.
- B: the pilot shows names pulled toward canonical spellings.
- A: **under our settings it affects only the first 30 s of each call (§2)**.
- E: names inserted into ordinary speech (5/70 control lines in the pilot).
- C: low.
- V: gold set, with name precision *and* damage to correct lines.

**T8. Glossary as `hotwords`.**
- P/H/B: as T7, but applied to every 30 s chunk.
- A: truncated at 223 tokens.
- E: hallucinations on short clips (2/140), and the most changes on control lines
  (38/70).
- C: low.
- V: as T7.

**T9. `condition_on_previous_text=True`, so the prompt persists.**
- E: repetition loops; this setting was deliberately turned off in Phase 1.
  Rejected unless new evidence appears.

**T10. Combining several models or runs (ROVER-style voting).**
- B: lower WER in the literature.
- E: word alignment across runs is itself error-prone.
- C: runs ×N GPU time and complex code. Out of proportion.

**T11. Forced alignment with a CTC model (WhisperX-style).**
- P: word timing.
- C: PyTorch plus wav2vec2 models, gigabytes of new dependencies.
- B: better seams.
- V: boundary error on gold.

**T12. Diarization inside a track (pyannote).**
- P: two people on one account or microphone.
- C: PyTorch plus a gated model.
- B: rare at this table: no evidence so far.

**T13. Detecting cross-track bleed.**
- P: one player's microphone picks up another, so the same words appear on two
  tracks.
- H: overlapping lines on different tracks with near-identical normalized text →
  flag.
- B: measured: rare (8 pairs).
- E: two people genuinely saying the same thing ("ok") — require at least 3 words.
- C: tiny.
- V: precision when reviewers open the flagged pairs.

### After recognition: improving the effective transcript

**T14. Deterministic text normalization** (French typography, numbers, casing).
- P: readability.
- B: cosmetic. Whisper already punctuates.
- E: changes meaning on edge cases; French typography has many exceptions.
- C: medium to get right.
- V: none worth doing yet.
- Internal **matching** normalization (case and accent folding for search and
  suggestions) is a different, safe thing: it never changes displayed text.

**T15. Confidence flagging.**
- P: finding errors.
- H: flag lines with low-probability content words.
- B: **weak for names** (median p 0.68–0.85, §2). Useful for crosstalk and
  garbled speech.
- E: noise from function words, limited by requiring more than 3 letters.
- C: tiny.
- V: the fraction of flagged lines that reviewers change, compared with random
  lines.

**T16. Suggestions from known variants.**
- P: names that recur within and across sessions.
- H: a token equal (after folding) to a recorded variant of a glossary entry →
  suggest the canonical spelling.
- B: catches recurring mishearings at almost no cost.
- E: a variant that is also an ordinary word (*marathon*, *sérine*, *Discord*)
  turns legitimate speech into a name.
- C: low.
- V: acceptance rate per variant; rejections of ambiguous variants.

**T17. Fuzzy or phonetic similarity to the glossary.**
- P: *new* misspellings (name A had 24).
- H: a French-oriented phonetic key plus edit distance.
- B: high recall on capitalized variants.
- E: many false positives on short words; it cannot see a name split into
  several ordinary words.
- C: low to medium.
- V: precision and recall against the variant sets reviewers confirm.

**T18. Re-transcribing a selected span.**
- P: a misheard line.
- H: re-decode the line's audio, optionally with the glossary.
- B: a second hearing.
- E: **the pilot shows short spans are unstable**, and with hotwords they can
  hallucinate.
- C: medium (the model loaded in a worker, roughly 10 s to load).
- V: acceptance rate of retry alternatives, and damage on lines already judged
  correct.

**T19. Re-transcribing the whole session with the glossary, as a new run.**
- P: names everywhere.
- H: run STT again once the glossary exists.
- B: one batch job, with the same context as the base run.
- E: **corrections are anchored to the old run's lines**, so switching runs
  orphans or misplaces them. And it inherits T7/T8's risks.
- C: about 1 h of GPU per session, plus a re-anchoring problem.
- V: gold set.

**T20. Correction candidates suggested by an LLM.**
- P: names and garbled phrases.
- H: send lines plus the glossary to a model and get proposed fixes.
- B: possibly good on context ("the barbarian" implies name B).
- E: confident, fluent inventions — exactly the "ambiguous speech becomes an
  asserted correction" failure. It sees text, not audio.
- C: a provider port, which is Phase 3 scope. A cloud provider needs the group's
  consent.
- V: acceptance rate and damage.

**T21. Bulk name correction.**
- P: hundreds of identical fixes.
- H: find every occurrence, review them in one list, apply.
- B: large effort savings.
- E: silently changes unrelated speech if it is a blind replace.
- C: medium.
- V: time per corrected token; reverted bulk items.

**T22. A keyboard-driven review interface with click-to-hear lines and words.**
- P: reviewer effort.
- B: large.
- C: medium (GUI).
- V: corrections per reviewer-hour.

**T23. Speaker-attribution tools** (reassign, mark as bleed, mark as a voice that
is not a participant).
- P: bleed, shared microphones, and a guest's voice captured on someone's
  microphone.
- E: confusing a player with a character, if the speaker list ever contains
  characters.
- C: low.
- V: speaker corrections per session.

**T24. Time-bound correction** with a waveform and dragging.
- P: lines that start late or end early (ADR 0008 seams).
- B: medium.
- C: a waveform widget is costly, while nudge buttons are cheap.
- V: boundary corrections, and the time each takes.

**T25. Reusing corrections across sessions.**
- P: the same names every week.
- H: a Chronicle-wide glossary, with variants recorded from corrections.
- B: grows with use.
- E: a stale or wrong variant is repeated everywhere.
- C: low.
- V: suggestion acceptance in the second and later sessions.

**T26. A SQLite index** (in roadmap scope, optional).
- P: speed and search.
- B: loading measured at 0.08 s per session, so no speed benefit. Cross-session
  search belongs to Phase 5.
- E: a second source of truth that can drift.
- C: schema, migrations, rebuild.

---

## 4. Critical evaluation

The questions asked of each candidate:
- Can it replace legitimate speech with campaign terms?
- Can it turn ambiguity into an assertion?
- Does it damage correct text?
- Does it confuse players with characters?
- Does it lose information?
- Does it weaken traceability?
- Is it worth its cost for multi-hour French sessions?
- Do the installed libraries actually support it?

| # | Verdict | Justification |
|---|---|---|
| T1 preprocessing | **Rejected** for Phase 2 | No evidence of a quiet-speaker problem (coverage 85–94%); denoising can damage speech; Discord already suppresses noise. Revisit only if per-speaker WER on gold shows an outlier. |
| T2 VAD tuning | **Rejected** | Already tried (ADR 0008), with no gain. |
| T3 per-region decoding | **Deferred** | It addresses real issues (seams, prompt scope) but trades context for precision, and the pilot shows short-context decoding is unstable. Changing the run format before a gold set exists would be guessing. |
| T4 decoding parameters | **Rejected** | Marginal gains for GPU hours; beam 5 is already the user's chosen accuracy setting (ADR 0007). |
| T5 other models | **Experimental** (harness only) | Possibly the largest lever, but untested on this audio. The Phase 2 evaluation harness makes it a measurement, not a debate. No model is adopted in Phase 2. |
| T6 force French | **Deferred** | No measured problem; it can be set per run already (`--language fr`). |
| T7 initial_prompt | **Rejected as configured** (works on only ~5% of a window); see T7′ in §5 | Configuring it would claim an effect it does not have. |
| T8 hotwords | **Experimental**, never the default | It is the only glossary channel that reaches every chunk, but it hallucinated and changed half the control lines in the pilot. It must beat the baseline on name accuracy *without* damaging correct lines on a gold set first. |
| T9 condition on previous text | **Rejected** | Repetition loops (ADR 0005). |
| T10 combining runs | **Rejected** | Cost and complexity out of proportion; alignment errors. |
| T11 forced alignment | **Deferred** | Heavy dependency; seam errors are fixable by hand with T24 for now. Revisit if reviewers spend much of their time on bounds. |
| T12 in-track diarization | **Deferred** | No evidence of shared microphones; heavy. |
| T13 bleed detection | **Accepted** (as a flag) | Tiny cost, and a privacy benefit: bleed can carry a non-consenting voice. It flags; it never excludes on its own. |
| T14 typographic normalization | **Rejected**; matching normalization **accepted** internally | Cosmetic rewriting of evidence-derived text adds risk for no trust gain. Folding for *matching* is invisible and safe. |
| T15 confidence flags | **Accepted, secondary** | Cheap and useful for garbled crosstalk, but shown to miss names, so it must not be presented as the main error finder. |
| T16 known-variant suggestions | **Accepted**, with ambiguity marking | Recurring mishearings are the measured main error. Variants that are also ordinary words are marked ambiguous: never pre-selected, always heard first. |
| T17 fuzzy/phonetic matching | **Conditional** | Accepted only to *gather candidates for a human* (clusters, §5), never to produce suggestions that can be accepted without looking. Precision is to be measured on the real session. |
| T18 short-span retry | **Rejected as specified** (line ±0.5 s); see T18′ in §5 | The pilot shows instability and hallucination on short clips. |
| T19 whole-session re-run feeding the transcript | **Rejected as a replacement**; see T19′ in §5 | Breaks the anchoring of corrections; unproven benefit. |
| T20 LLM suggestions | **Deferred** to Phase 3 or later | It needs the provider port (Phase 3), needs consent for cloud use, and is exactly the confident-invention failure. If added later, it is just another suggestion source in the same record. |
| T21 bulk correction | **Accepted**, as reviewed per-occurrence corrections | It must be N individual, checkable corrections sharing a batch ID, never a find-and-replace rule. |
| T22 keyboard review UI | **Accepted** | This is the core of the phase. |
| T23 speaker tools | **Accepted** | The speaker list contains participants only; characters are not speakers (Phase 3 handles in-character speech). |
| T24 time bounds | **Accepted**, with nudge buttons and snap-to-word; waveform **deferred** | Cheap and adequate; revisit from measured effort. |
| T25 cross-session reuse | **Accepted**, through the glossary and suggestions only | Never automatic application. |
| T26 SQLite | **Deferred** | No measured need (0.08 s loads); a second source of truth adds drift risk. The roadmap marks it optional. |

**Demonstrated** (measured on this machine or this data): the error profile in §2;
confidence missing names; bleed being rare; load speed; prompt scope and hotword
truncation (read from the installed source); pilot behaviour (changes and
hallucinations, not accuracy). **Plausible but untested**: every accuracy claim
about T5, T7, T8, T17 and T18, and any reviewer-effort saving.

---

## 5. Second exploration: answering the weaknesses

The critique leaves five weaknesses:
- **W1.** STT-side glossary use is unproven and partly broken.
- **W2.** Short-span retries are unstable.
- **W3.** Re-runs orphan corrections.
- **W4.** Name errors are confident, varied, and not always capitalized.
- **W5.** We cannot measure anything without human-verified text, and reviewing
  7,000 lines is too slow.

**N1. Name clusters (new, addresses W4 and W5).** Before any glossary exists,
group the session's name-like tokens by phonetic key and edit distance. Name-like
means capitalized mid-sentence at least once, or similar to a glossary entry.
Each cluster becomes **one card**, for example: "76 tokens may be the same name:
*name A* (37), 23 other spellings…". The card shows frequencies, a few contexts
with play buttons, and a checkbox per spelling and per occurrence.

The reviewer picks or types the canonical spelling, unticks the members that are
not this name, and applies. One action:
- creates or updates the glossary entry;
- records every confirmed spelling as a variant;
- writes one correction per ticked occurrence, sharing a batch ID.

This turns the measured dominant error (names A–D: about 230 tokens) into a
handful of reviewed decisions. It also builds the glossary on the first session
without a separate admin task. The clustering only proposes; nothing is applied
without a tick.
- Risk: two names merged in one cluster. Mitigation: per-spelling and
  per-occurrence unticking, with audio.
- Risk: missing names heard as ordinary words. Mitigation: N3.

**N2. Separating deterministic layers from probabilistic ones (addresses the
"observations vs hypotheses" principle).** Four layers, each with its own storage
and label in the UI:
1. raw STT (`stt/<run>/`), immutable;
2. deterministic, reversible projection: line splitting (ADR 0008) and the
   frozen review base (N4);
3. **suggestions**: computed and labelled with their generator and version.
   They are never stored as transcript content;
4. **approved corrections**: only these change the effective text, and each one
   is a human act with an author.

A suggestion becomes a correction only by a click (or a tick in a reviewed
batch). The correction records which suggestion and generator it came from.
Glossary-derived matching is deterministic code, but its output is still a
*hypothesis*: "*marathon* is a known variant of Marata" is an observation, and
"this *marathon* is Marata" is a hypothesis.

**N3. Comparative reading with a glossary run (new combination, addresses W1, W2,
W3 and W4).** Instead of replacing the transcript (T19) or re-decoding short
spans (T18):
- run STT again over the whole session, or over selected windows, with the
  glossary as `hotwords`, as a **new, separate run**;
- align its words to the base lines by time;
- show a line's disagreement as an **alternative reading**, a suggestion with
  audio.

Why this is better than T18 and T19:
- the same full-window context as the base run, so there are no unstable short
  clips;
- no re-anchoring, because suggestions become corrections on base lines;
- the disagreements themselves are a suspicion signal, and they can catch names
  heard as ordinary words that N1 cannot see.

Cost and risk:
- costs GPU time (about 1 h per session);
- shares T8's hallucination risk, but hallucinations surface as rejectable
  alternatives, not text.

Effectiveness is *measured* (N5): the acceptance rate of alternatives, and how
often an alternative disagrees with a line already marked correct.

**N4. A frozen review base (addresses W3).** When review starts, the current line
projection is copied once into `corrections/lines.jsonl`, written with
`write_new_file` and hashed. Corrections refer to these line IDs. A later change
to the splitting rule, a re-export, or a new STT run can no longer move or orphan
a correction. Each correction also stores its target's previous value. Folding
refuses (and reports) any event whose stored previous value does not match, so a
mismatch is visible instead of misapplied. Moving corrections to another run
("rebase") is deferred: it needs a reviewed migration, not an automatic one.

**N5. Reviewed text as the reference set (new, addresses W5).**
- Every line a reviewer corrects *or marks reviewed* becomes local gold text.
- An **audit sample** mode removes selection bias: Historia picks N random lines
  (default 100, spread over speakers and the length of the session) for careful
  review. That sample gives an unbiased error rate for the base run.
- The evaluation harness re-decodes only those spans' *windows* under an
  experimental configuration (model, hotwords, per-region decoding) and reports:
  - word and character error rates;
  - name precision and recall;
  - a **damage rate**: the share of reviewer-confirmed lines that the new
    configuration changes.

The gold stays in the Chronicle and is never committed. Every experiment,
including failures, is appended to `<Chronicle>/evaluation/runs.jsonl`. T5, T7′,
T8 and T3 are decided this way, after the human checkpoint has produced gold.

**N6. Triage instead of exhaustive review (addresses W5).** The review queue is
ordered:
1. name cluster cards;
2. lines with suggestions (known variants, alternative readings);
3. flags (bleed pairs, low-confidence content words, very long lines);
4. the audit sample;
5. everything else, optionally.

A progress panel shows what is resolved. Phase 2's exit criterion asks for
sessions corrected *for names and speakers*, which this order reaches without
reading all 7,000 lines.

**N7. Preserving uncertainty in the record.** A reviewer may mark a line
*unclear* (inaudible or ambiguous) with a note instead of guessing, or keep the
text and mark a token uncertain. Exports show the mark. An unclear line is a
legitimate final state, not an unfinished one.

**N8. Glossary entries are spellings, not entities.** A glossary entry is
"canonical spelling + kind + variants". It does not claim that two mentions refer
to the same character: entity resolution is Phase 5 ("no premature merging").
Glossary kinds are campaign terms only (character, place, organization, creature,
item, term, other). Participants are never glossary entries, and glossary entries
are never speakers.

### Critique of the second-round ideas

- **N1** depends on Whisper capitalizing names most of the time (true for names
  A–D on this data) and on cluster precision. *Validation:* run it on the real
  session and count spellings a reviewer has to untick. If precision is poor,
  N1 still works as a list sorted by frequency, with more unticking.
- **N3** costs an hour of GPU per session, and its benefit depends on T8. It is
  opt-in and labelled experimental until N5 measures it. An alternative reading
  is never pre-selected.
- **N4** duplicates a few MB per session (acceptable). It makes Phase 2
  corrections specific to one base; that is the honest choice until rebasing is
  designed.
- **N5** produces gold only after review. Phase 2 therefore ships the harness and
  baseline metrics; the experiments run at and after the checkpoint. That
  ordering is a feature: no STT change is adopted on intuition.
- **N6/N7** are cheap UI policies. Their risk is reviewers treating "unclear" as
  an easy way out; the audit sample makes that visible.

### Third iteration: one unresolved weakness

Span retry (T18) was rejected, yet a reviewer listening to a garbled line
reasonably wants "listen again".
- **T18′.** Re-decode the *whole speech stretch* around the line on the same
  track: at least 20 s and at most 30 s, centred on the line. This keeps
  context and fits in one Whisper chunk, so `initial_prompt` applies too (T7′).
- Map the output back to the line's time span by word timestamps, and show the
  result as an alternative reading.
- It still needs a loaded model, which means about 10 s and 3 GB of VRAM, in the
  worker process.

Decision: **experimental, through the CLI and harness only**. It becomes a GUI
button only if its alternatives are accepted more often than N3's on the audit
sample. Further exploration is unlikely to change the Phase 2 architecture:
every remaining question is now empirical and has a measurement path (N5).

---

## 6. Decision record

### Accepted for Phase 2
1. **Review overlay with a frozen base** (N4, ADR 0009).
   - An append-only `corrections.jsonl` of correction events.
   - Kinds: text, speaker, bounds, split, exclude, unclear, reviewed, and
     dismissal of a suggestion.
   - Each event records author, time, reason, previous value, new value, source
     span, origin and `supersedes`.
   - Undo is a new event. Any revision can be rebuilt by folding the first *n*
     events.
2. **Effective transcript** view and export (`effective.jsonl`, `effective.md`)
   next to the untouched raw exports. Every effective line keeps base line, STT
   segment, raw pointer, source track and chunk spans, and the IDs of the
   corrections applied to it.
3. **Playback** of any line or word from the original chunks: this speaker only,
   or all speakers mixed, with pre- and post-roll. PortAudio through
   `sounddevice`, behind a port with a fake for tests (ADR 0011).
4. **Review page**: session picker, line table, filters, detail panel, keyboard
   flow, history per line, revert.
5. **Speaker tools**:
   - reassign to another participant (the source track is unchanged);
   - mark as bleed;
   - mark as a voice that is not a participant (hidden from effective exports,
     with deletion offered).
6. **Time bounds**: nudge, snap to words, split a line.
7. **Campaign glossary** (ADR 0010).
   - A Chronicle-level append-only journal holding entries (canonical spelling,
     kind, note) and variants (with the correction that taught them, and an
     *ambiguous* mark).
   - It is offered inline whenever a text correction changes a name-like token.
8. **Suggestions**:
   - known-variant suggestions, with ambiguous variants never pre-selected;
   - **name cluster cards** (N1);
   - bulk application as a reviewed list of individual corrections with a batch
     ID, which can be reverted as a batch.
9. **Flags**: bleed pairs, low-confidence content words (secondary), very long
   lines, overlap, unclear. Plus a triage queue and progress panel (N6) and an
   audit sample (N5).
10. **Evaluation harness** (N5):
    - metrics: WER, CER, name precision and recall, speaker and bounds
      correction rates, damage rate, correction effort;
    - `historia eval`;
    - an append-only experiment journal in the Chronicle, failures included;
    - synthetic text fixtures in the repository.
11. **Glossary-assisted comparative run** (N3): opt-in, run as a new STT run with
    `hotwords`. It records the glossary revision, the exact hotword string, its
    token count and whether it was truncated. Its disagreements appear as
    alternative readings. The plumbing is accepted; its *usefulness* is
    experimental.
12. **Export and deletion with a preview of every affected artifact.**
    - Export a session (choose effective transcript, raw transcript, corrections
      and glossary, audio) to a zip.
    - Delete derived artifacts (always rebuildable), a non-base STT run, or a
      whole session. Each needs a typed confirmation and is logged in a
      Chronicle-level `deletions.jsonl` (no content).
    - Deleting one participant from a session is the last increment.

### Experimental (built only as measurement; adopted only on evidence)
- **T8** hotwords as a default for new runs.
- **T7′** `initial_prompt` with ≤ 30 s decodes.
- **T18′** context-preserving span retry.
- **T5** other models (`large-v3-turbo`, French fine-tunes).
- **T3** per-region decoding.
- **T17** phonetic matching beyond clusters (for example, word n-grams that
  sound like a name).

The criterion for each is on the audit sample and reviewed gold: better name
F1 *and* a damage rate below an agreed threshold (proposed: ≤ 2% of confirmed
lines changed) *and* no stock hallucinations.

### Deferred
- T11 forced alignment; T12 in-track diarization; T20 LLM suggestions (Phase 3
  or later, as one more suggestion source);
- rebasing corrections onto a new run;
- SQLite index (T26); waveform editing; line merging; playback speed control;
- typographic normalization; cross-session search (Phase 5).

### Rejected
- T1 preprocessing and T2 VAD retuning (no evidence of benefit, risk of damage).
- T4 decoding sweeps (cost without benefit; beam 5 is a user decision).
- T7 `initial_prompt` on 10-minute windows (it would claim an effect it does not
  have).
- T9 conditioning on previous text (repetition loops).
- T10 voting across runs.
- T18 line ±0.5 s retries (unstable, hallucinations).
- T19 re-runs that replace the transcript.
- Find-and-replace rules applied at render time (silent modification of
  unrelated speech).
- Any automatic promotion of a suggestion to a correction.

### Remaining uncertainties, and the evidence that would change these decisions
- **Does hotword guidance improve names without damage?** The audit sample plus
  reviewed name clusters decide it. A clear win would make hotwords the default
  for new runs, with an ADR.
- **Cluster precision on other campaigns**, for example sci-fi names, English
  terms, or nicknames like *Tech Tina* that Whisper may split. If precision is
  poor, fall back to frequency-sorted lists.
- **How much reviewer time goes to bounds?** If it is significant, revisit T11 or
  T3.
- **Are microphone bleed and guest voices really rare?** Measure over more
  sessions; if not, revisit T12.
- **Reviewer effort per session hour.** This decides whether full review or
  triage is the norm, and feeds Phase 4's review-burden risk.
- **`sounddevice` on operators' machines.** PortAudio with WASAPI or MME is
  standard on Windows, but it is untested on other PCs.

### Comparison with a simpler alternative

**The simpler design: S.**
- A text overlay where the reviewer edits a line's text, speaker or bounds.
- A play button.
- A glossary edited by hand in a dialog.
- No suggestions, clusters, flags, comparative runs or harness.

| | S (simpler) | Accepted design |
|---|---|---|
| Evidence safety | Same (overlay plus frozen base) | Same |
| Names in the real session (names A–D, about 230 tokens) | About 230 individual edits, each with a play-and-type cycle | About 4–6 cluster decisions plus unticking |
| Glossary | A separate admin task (violates the roadmap's "grows out of review") | Built by the corrections themselves |
| Finding errors | Reading everything (7,103 lines) | A triage queue, with an honest note that flags miss some names |
| Knowing if an STT change helps | Intuition | Measured damage and name accuracy on gold |
| Extra code | — | Clusters, suggestions, flags and harness: all deterministic and unit-testable, no new heavy dependencies |

S is safe but makes review cost roughly proportional to the number of errors,
and it leaves STT improvements unmeasurable. The added pieces are deterministic
and cheap. The risky ones (STT glossary use, retries) are kept *out* of the
default path and behind measurement.

An even simpler option, editing `transcript.md` in a text editor, loses
provenance, the audio link and the effective/raw separation. It is ruled out by
the hard rules.

---

## 7. Reviewer experience

A **Review** tab sits next to Record and Sessions. Opening a transcribed session
creates its review base on the first correction, not on viewing.

**Layout.**
- *Top bar*: session picker (transcribed sessions of the Chronicle), reviewer
  name (asked once and kept in settings), revision number, and Export…
- *Left, the queue*: Names (cluster cards and glossary), Suggestions, Flags,
  Audit sample, All lines. Each shows a count of what remains open.
- *Centre, the transcript table*:
  - columns: time, speaker, effective text, markers (✎ corrected, ⚑ flagged,
    ⇄ overlap, ✓ reviewed, ? unclear);
  - filter by speaker, marker or text search;
  - excluded lines are hidden unless "show excluded" is on.
- *Right, the detail panel* for the selected line:
  - **raw text** (read-only, as heard by the run) above **effective text**
    (editable);
  - words shown as chips with their probability as a faint underline: click a
    word to hear it, double-click to edit it;
  - speaker selector (participants only);
  - start and end with ±100 ms nudges, plus "snap to first/last word";
  - Split here; Mark bleed / Not a participant / Unclear / Reviewed;
  - the history of this line (each revision: who, when, why, before → after)
    with Revert on each entry.

**Keyboard.**
| Key | Action |
|---|---|
| ↑ / ↓ | Move between lines |
| Space | Play or stop the selected line (this speaker) |
| Shift+Space | Play the line with all speakers mixed |
| Enter | Edit the line's text |
| Ctrl+Enter | Save the edit |
| Esc | Cancel the edit |
| R | Mark the line reviewed and move to the next one |
| U | Mark the line unclear |
| Ctrl+Z | Revert this line's last correction (as a new event) |

**Correcting a name once.** The reviewer edits "Sérine" to "Seryn" and saves. An
inline strip (not a modal dialog) appears under the editor:

> Seryn looks like a name. **Add to glossary** as `character ▾`, with "Sérine" as
> a variant · **…and find other "Sérine"** · Not a name

"…and find other" opens the occurrence list (below), pre-filtered to that
variant.

**Correcting a name everywhere (occurrence list).**
- One row per occurrence: time, speaker, the line with the token highlighted,
  play, and a checkbox.
- *Exact variants* are pre-ticked unless the variant is marked ambiguous.
  *Similar spellings* and *ambiguous* matches start unticked, with an "ambiguous:
  listen first" badge.
- The footer reads "Apply 41 corrections (Sérine → Seryn)", followed by a
  preview of the diff.
- Applying writes 41 events with one batch ID. "Undo batch" writes 41 revert
  events.

**Name cluster cards.** These have the same list, grouped by spelling first. The
reviewer chooses the canonical spelling (or types one), sets the kind, unticks
spellings or occurrences that are other words, and applies. The glossary entry,
the variants and the corrections are written in one action. "Not a name"
dismisses the cluster, as an event, so it stays dismissed after a restart.

**Comparing raw and effective.** The detail panel always shows both. A toolbar
toggle switches the table between effective and raw text. Changed words are
highlighted.

**Safety.**
- Nothing is ever deleted from the review. Excluded lines stay one toggle away.
- Undo is always a new revision. Export names the revision it was made from.
- Two windows cannot review the same session at once: the review lock says so
  instead of interleaving writes.

**Export, delete, rebuild** (Sessions tab, "Manage…").
- Every action opens a preview listing each file: path, size, and what it is
  (evidence / derived / review record), with the action (delete, rewrite, copy).
- Evidence deletions require typing the session title.
- Rebuilding derived artifacts (transcript, effective export) needs no
  confirmation, since nothing is lost.

## 8. Evaluation and testing

**Metrics** (`historia.evaluation.metrics`, plain Python with no new dependency):
- **WER and CER** after matching normalization: case-folded and punctuation
  stripped, *accents kept* because French spelling matters. A folded variant is
  also reported.
- **Name precision and recall** per glossary entry, from the word alignment
  between reference and hypothesis. A name inserted where the reference has
  ordinary words counts against precision: this catches a legitimate *Discord*
  turned into a character name.
- **Speaker correction rate**: lines whose effective speaker differs from the
  base, plus bleed and non-participant marks.
- **Boundary error**: mean and 95th-percentile |Δstart| and |Δend| on
  bounds-corrected lines.
- **Damage rate**: of the lines marked reviewed with no text change, the share
  an experimental configuration changes.
- **Correction effort**: events per session hour by kind and origin (manual,
  bulk, suggestion), plus review time estimated from event timestamps (gaps over
  5 min excluded).

**Fixtures** (synthetic, in `tests/fixtures/review/`, no real speech). Each is a
small `segments.jsonl` run, or a base plus a correction journal, with reference
text:
- *Seryn* heard as *Sérine* (name), next to the ordinary word *sérine*, which
  must not be suggested.
- *Marata* heard as *Maratha* and *marathon*. *marathon* is also used literally
  in another line, so it is ambiguous: never pre-ticked.
- *Tech Tina* reduced to *Tech* or *Tina*. The cluster must offer the two-word
  canonical form without matching every *tech*.
- French with English and sci-fi terms ("on passe en hyperespace, check le warp
  drive"). No suggestion may touch them unless they are in the glossary.
- A misattributed speaker (bleed duplicate on two tracks); a line with a wrong
  boundary; overlapping speech kept on both tracks.
- A correction later superseded, then reverted. Every intermediate revision is
  rebuilt exactly.

Audio-level synthetic fixtures use the existing English SAPI voices: a span
containing "Seryn" and "Marata" for playback and slow hotword tests. **There is no
French TTS voice on this machine**, so French audio fixtures are not possible
here; the real-session gold covers French.

**Reference datasets.**
- In-repository: the synthetic fixtures above, used for unit and regression
  tests.
- Local only: the real session's audit sample and reviewed lines, produced at
  the checkpoint. `historia eval` compares configurations against them, and
  results (failures included) go to `<Chronicle>/evaluation/runs.jsonl`. The
  2026-11-22 pilot is preserved there as the first entry.

**Invariant tests in every increment.** Hash every raw file (chunks, `run.json`,
raw windows, run `segments.jsonl`, base lines) before and after each review
operation and assert they are byte-identical. Kill the process mid-append and
assert the journal reads back with at most one torn line. Restart and assert the
effective transcript is identical.

## 9. Deletion: the one sanctioned rewrite

Deleting a participant's data from a session (for example, at their request
after the session) is the only operation that removes content from raw files:
- their track folders;
- their raw STT windows;
- their segments in each run's `segments.jsonl`;
- their base lines and the corrections targeting those lines.

Rules:
- The preview lists every file and how many records each loses.
- Execution re-checks that the listing hasn't changed.
- Mixed files are rewritten with `replace_file`, keeping everyone else's
  records byte-for-byte.
- The deletion is logged in `deletions.jsonl` and `audit.jsonl` with counts and
  hashes, never content.
- `run.json` gets `redacted: true`, so later readers know a run was cut.

This is the last increment of the phase because it is the most dangerous code.
It is tested against fixtures only.

---

## 10. After implementation: what the real session showed

Measured on a scratchpad copy of the real session, with names anonymized:
- **Clusters.** Name clustering found 58 cards, 52 of them with several
  spellings. The seven largest are all real recurring names, with token and
  spelling counts of 93/10, 71/13, 48/4, 38/6, 36/4, 26/8 and 21/8. This
  confirms N1: a handful of cards covers the dominant error. The noise is mostly
  ordinary words that Whisper capitalized once or twice; they sort last because
  cards are ordered by how often a spelling is *capitalized*.
- **Split names.** One name can still be split over two or three cards (a rare
  spelling family clusters on its own). Choosing the same canonical spelling on
  each card merges them into one glossary entry.
- **Flags.** 6.9% of lines are flagged, consistent with §2. Bleed is rare
  (5 pairs).
- **Hotword budget.** With the real tokenizer, 5 names use 10 of the 223
  hotword tokens, so the truncation limit allows roughly 100 names.

These numbers change no decision in §6. The open question remains whether
glossary hotwords help without damage. It is answered by `historia eval` once
reviewers have produced gold text.
