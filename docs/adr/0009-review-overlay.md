# 0009 — Review overlay: frozen review base and append-only corrections

- Status: Accepted (user approved the Phase 2 plan, 2026-11-22)
- Date: 2026-11-22

## Context

The user clarified (2026-11-22) that **the Phase 2 output, the corrected
transcript, is the reference for all later information extraction**. Keeping the
Phase 1 output is acceptable but not strictly required. This design keeps it,
because doing so costs little and the overlay needs it as its base. It is a
design choice, not a product requirement, and a later ADR may relax it (for
example, to drop superseded STT runs).

Phase 2 lets reviewers correct transcripts without touching evidence
(`docs/plans/phase-2-design.md`). Corrections need a stable target. Transcript
line IDs depend on the line-splitting rule: when ADR 0008 changed the rule,
every split line got a new ID. A new STT run produces entirely new segments. If
corrections pointed at `transcript/segments.jsonl`, which is rebuildable and
replaced atomically, a re-export or a re-run could silently orphan them or attach
them to the wrong line.

Measured on the real session (7,103 lines), loading and parsing all lines takes
0.08 s, so no database is needed for speed.

## Decision

**A frozen review base per session.** The first correction of a session writes:

```text
sessions/<session>/corrections/
├── base.json          # written once: base id, stt_run_id, line rule (export
│                      # schema, split gap, max word), line_count, lines_sha256,
│                      # created_utc, created_by
├── lines-<base>.jsonl # written once (write_new_file): the line projection at that moment
├── corrections.jsonl  # append-only correction events (fsynced, torn-tail tolerant)
├── audit-sample.json  # seeded random sample of base lines, written once (Phase 2 flags)
└── .lock              # review lock: one reviewing process per session
```

The lines file is never rewritten, except by deleting a participant's data (design study §9), which also rewrites `base.json`. Opening a session checks its hash against
`base.json`. A mismatch is reported, and the session opens read-only. Phase 2
has one base per session. Moving corrections onto a new run ("rebase") is
deferred: it needs a reviewed migration, not an automatic one.

**Correction events.** Each line of `corrections.jsonl`:

| Field | Meaning |
|---|---|
| `schema_version`, `id` (UUID), `seq` | `seq` is 1, 2, 3…; the revision after applying this event |
| `utc`, `author` | Reviewer name from settings |
| `kind` | `text`, `speaker`, `bounds`, `split`, `exclude`, `unclear`, `reviewed`, `dismiss` |
| `target` | `{base_id, line_id}` (split children have IDs derived from the parent and the event) |
| `before`, `after` | The changed field(s) as they were in effect, and as they become |
| `source_span` | `{track_id, start_offset_ns, end_offset_ns}` of the line when corrected |
| `reason` | Free text or a quick reason (misheard name, wrong speaker, bleed, timing, noise) |
| `origin` | `{type: manual / bulk / suggestion / cluster / revert, batch_id?, suggestion?, generator?, glossary_revision?, stt_run_id?}` |
| `supersedes` | The previous event in effect for the same line and field, if any |
| `reverts` | For undo: the event being undone |

Rules:
- **Effective transcript = fold(base lines, events in `seq` order).** Revision
  *n* is the fold of events with `seq ≤ n`, so every earlier effective
  transcript can be rebuilt.
- **Check before applying.** An event applies only if its `before` equals the
  value in effect. Otherwise the fold skips it and reports a conflict; it never
  guesses. This catches a corrupted journal, a hand edit, or a wrong base.
- **Undo is a new event.** It has the same kind, `after` set to the undone
  event's `before`, and `reverts` set. Batch undo writes one revert per event in
  the batch.
- **A speaker correction never changes the source track.** The audio of a line
  stays on the track it was heard on. Speakers are participants only, never
  characters.
- `exclude` (bleed, a voice that is not a participant, noise) hides a line from
  effective exports; it deletes nothing. `unclear` is a legitimate final state.
- Suggestions are not stored as content. Accepting one writes a normal event
  whose `origin` records the generator and its inputs. Dismissing one writes
  `dismiss`, so it stays dismissed after a restart.

**Effective exports** (rebuildable, next to the untouched raw exports):
- `transcript/effective.jsonl` and `transcript/effective.md`;
- `transcript/effective.json` with base id, revision, journal hash and
  generation time.

Each effective line carries:
- its base line ID, STT segment ID, raw pointer, source track and chunk spans
  (re-cut to corrected bounds);
- its raw text;
- the IDs of the corrections applied to it.

**No SQLite index in Phase 2.** The files are the only source of truth. An index
can be added later, as a projection, when cross-session search (Phase 5) or a
measured slowdown needs one.

## Consequences

- Raw audio, raw STT output, run segments and the base are never written by
  review. Tests hash them before and after every operation.
- Re-exporting or re-transcribing a session cannot move or orphan a correction.
  The cost is that corrections belong to one base until rebasing is designed.
- The frozen lines duplicate a few MB per session.
- Any revision, and who changed what and why, can be reconstructed from one
  journal.
- A crash loses at most the event being appended. A torn last line is reported
  and ignored, as in `audit.jsonl`.
