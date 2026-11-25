# 0014 — Discourse classification: one joint call per window, five dimensions

- Status: Accepted (user approved the Phase 3 plan, 2026-11-25)
- Date: 2026-11-25

## Context

Phase 3 labels every transcript line with the kind of discourse it is. Lines are
noisy (WER about 8 %), short (median 8 words), and often only make sense with what
comes after ("I'm going to kill the baron." … "Fine, I'll ask him instead."). Labels
must not decide canon (Phase 4) and must not filter material.

Four approaches were compared (`docs/plans/phase-3.md` §2): per line with context,
summary then labels, a joint call per window, and the whole session in every call.
No experiment was run to choose; the choice rests on the arguments recorded there.

## Decision

1. **One call per window** returns the conversational exchanges (short description
   first) and the labels of every target line.
2. **Windows partition the session.** A window has 60–100 target lines, cut at the
   longest silence in that range, and 25 read-only context lines on each side. Each
   line is a target exactly once, so windows cannot disagree and need no
   reconciliation. They share no state, so they run in parallel and are retried alone.
3. **No text produced by a model is an input to another call.** Descriptions are for
   display. Labels point at source lines; the transcript stays the only evidence.
4. **Five independent dimensions:** `topic` (multi-valued), `mode`, `act`,
   `sincerity`, `fiction`; plus `garbled`, `confidence`, `because`, `note`. A line may
   carry several label sets, each anchored by an exact quote that code locates.
   - `topic` replaces `relevance`, which depends on the consumer.
   - Jokes and sarcasm are `sincerity`, not a speech act.
   - `abandoned` and `recalled` keep dropped plans and recaps from reading as events.
   - There is no label for lying: a lie is a character's `claimed` assertion.
5. **Event-asserting** is derived: `fiction` is `narrated` or `declared`, and
   `sincerity` is neither `joke` nor `sarcasm`. A line wrongly made event-asserting is
   the dangerous error the regression gate forbids.
6. **The review queue comes from rules** (contradictions, event-asserting with
   garbled text) before self-reported confidence.

## Consequences

- About 52 calls for a 4.6-hour session. Cost and quality are measured at the
  checkpoint, not before.
- A line clarified more than about 25 lines past its window is missed. Raising the
  context is a parameter, recorded in the run.
- Exchanges do not cross window edges; a conversation cut by one appears twice.
- Splitting a line leaves its parts unlabelled until the next run.
- Revisit if the checkpoint shows dangerous errors that context would have prevented.

## Rejected

- **Per line:** ~4,000 calls, each re-deriving the exchange, inconsistently.
- **Summary first:** labels inherit whatever the summary got wrong or left out.
- **Running summary between windows:** one misreading spreads through the session, and
  windows become sequential.
- **Whole session per call:** hours of hindsight describe what a line turned out to
  be, not what it was when said. That judgment is Phase 4's.
- **Overlapping targets with voting:** more cost and a reconciliation rule, to fix a
  conflict that partitioning avoids.
