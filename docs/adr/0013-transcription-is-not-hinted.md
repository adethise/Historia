# 0013 — Transcription is never hinted with names

- Status: Accepted (2026-11-25)
- Date: 2026-11-25
- Amends: 0010 ("Glossary use in STT", the `alt-reading@1` generator, "Explicit hint
  lists and the checkpoint evaluation"); settles its open question

## Context

ADR 0010 left one question open: should the glossary hint speech-to-text, and how.
The Phase 2 checkpoint answered it with whole-session runs, rules fixed in advance,
and a listening sample of 160 lines (`docs/plans/phase-2-hint-evaluation.md`):

- Hinted runs lose speech: 13 % of words with four names, 25 % with the glossary,
  38 % with 16 names. They also write subtitle credits and print the hint list.
- Taking only the names from a hinted run leaves the rest of the text alone. The
  best variant (four names) wrote 2.7 % wrong names against a limit of 2 %, on a
  sample too small to settle that limit.
- The raw transcript gets 26 % of names right. Name cards and manual fixes had
  already brought the same lines to about 78 %, with no wrong names.

## Decision

1. No transcription passes names to the model, as `hotwords` or as
   `initial_prompt`. There is no setting for it.
2. Names are fixed in review: the glossary, name cards, suggestions and bulk
   correction.
3. What existed only to try hints is removed:
   - Sessions tab: the "Glossary comparison run" checkbox;
   - Review tab: alternative readings (≈, filter, "Use this reading") and the
     verification sample (◇, filter, counter);
   - command line: `historia transcribe --glossary-hotwords` and `--hotwords`,
     `historia eval stt --hotwords`.
4. What stays, outside the window:
   - `transcribe_session(purpose="comparison")`, and reading and deleting existing
     comparison runs. Evidence already recorded stays valid, and corrections whose
     origin is `alt-reading@1` still apply;
   - `historia eval stt --glossary-hotwords` / `--glossary-prompt`, which only
     measure, and write no transcript;
   - the evaluation rules (`evaluation/hints.py`) and the score script. A recorded
     `verification-sample.json` stays in its Chronicle as evidence.
5. The audit sample stays: it measures transcription quality, hints or not.

## Consequences

- Names heard as ordinary words are not found by name cards. In the sample, these
  were 21 of 66. They need listening, or a later suggestion source with its own
  evidence.
- To revisit, run a new protocol on a session the glossary has not seen, with a
  sample large enough for its limit. The alternatives and what would reopen each are
  listed in the evaluation document. Commit 328fcf6 has the removed options.
