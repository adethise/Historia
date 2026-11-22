# 0010 — Campaign glossary, suggestions, and glossary use in STT

- Status: Accepted (user approved the Phase 2 plan, 2026-11-22, adding the
  durability requirement below)
- Date: 2026-11-22

## Context

Measured on the first real session (`docs/plans/phase-2-design.md` §2):
- **Names are the main error.** One recurring name appeared in 24 spellings
  (76 tokens), and three others in 18, 9 and 10.
- **Whisper is confident when it is wrong on names.** Their median word
  probability is 0.68–0.85, so confidence flags miss most of them.
- Names are sometimes heard as ordinary words, and some name-like words are
  legitimate (*Discord*).

A pilot re-decoded 140 real spans with a 9-name glossary:
- The glossary pulled names toward canonical spellings.
- It also put names into 4–5 of 70 control lines.
- `hotwords` produced 2 stock "Sous-titrage …" hallucinations.

Reading the installed faster-whisper 1.2.1 source showed:
- With our `condition_on_previous_text=False`, **`initial_prompt` affects only
  the first 30 s of each `transcribe()` call**, about 5% of a 10-minute window.
- **`hotwords` is re-sent with every 30 s chunk but truncated to 223 tokens.**

## Decision

**Glossary storage.** One glossary per Chronicle, because names recur across
sessions:

```text
<Chronicle>/glossary/
├── glossary.jsonl   # append-only events
└── .lock
```

Events:
- `entry_created {entry_id, canonical, kind, note}`;
- `variant_added {entry_id, variant, ambiguous, origin: {session_id, correction_id | batch_id}}`;
- `variant_removed`, `entry_renamed`, `entry_retired`.

- `spelling_rejected {spelling, entry_id?, note, origin}`: a reviewer decided this
  spelling is *not* this name (or not a name at all), for example "Discord is
  not name C". Cluster dismissals and "not a name" answers are recorded here,
  so they are not asked again.

**Glossary knowledge survives restoring a backup (user requirement,
2026-11-22).** If a reviewer improves the glossary, then restores an earlier
backup and transcribes the same session again, the glossary must still be
available. So the glossary is not stored only next to the session or the
Chronicle:

- **Chronicle level, not session level.** Restoring or re-transcribing a
  session never touches the glossary.
- **A per-user mirror outside the Chronicle**:
  `%APPDATA%\Historia\glossaries\<chronicle_id>\glossary.jsonl`. Every event is
  appended to both files.
- **Reconcile on open.**
  - Every event has a UUID, so merging is a union. When a Chronicle is opened,
    events present in one copy but missing from the other are appended to the
    copy that lacks them, without duplicates.
  - The window reports "N glossary changes restored from your local copy" (or
    from the Chronicle).
  - Entries are folded in `(utc, id)` order, so both copies give the same
    glossary.
  - Restoring an old Chronicle backup therefore cannot erase later glossary
    work. To undo glossary work on purpose, retire the entry or remove the
    variant, as a new event.
- **Export and import.** The glossary can be saved to a file and imported into
  another Chronicle or machine. Import is the same union merge, shown as a
  preview first.
- **Provenance outlives the session.** Every `variant_added` and
  `spelling_rejected` event keeps its origin: session, correction or batch, and
  STT run. It stays meaningful even if that session's review journal no longer
  exists after a restore.
- **Reuse.** When a session is transcribed again, the review uses the current
  glossary straight away:
  - known-variant suggestions;
  - cluster cards that start from existing entries;
  - previously rejected spellings that are not offered again;
  - the opt-in hotword run, which records the glossary revision it used.

The glossary's revision is its event count. An entry is a **spelling target, not
an entity**: it doesn't claim that two mentions are the same character (entity
resolution is Phase 5). Kinds are character, place, organization, creature, item,
term, other. Participants are never entries, and entries are never speakers.

**How the glossary grows.**
- It grows from the correction flow. When a saved text correction changes a
  name-like token, the editor offers, inline:
  - add the new spelling as an entry (or attach it to an existing one), keeping
    the old spelling as a variant;
  - find the other occurrences of that spelling.
- Name cluster cards write an entry, its variants and the corrections in one
  action.
- A variant that is also an ordinary word is marked `ambiguous`. The reviewer
  sets the mark; Historia proposes it when the misheard form is itself lowercase
  (*marathon*). Separately, a lowercase occurrence of a capitalized variant
  (*la sérine* for *Sérine*) is always treated as ambiguous, with no mark needed.

**Suggestions are hypotheses, never content.** Suggestions are computed on
demand by deterministic generators, each with a name and version:
- `known-variant@1`: a token equal, after case and accent folding, to a recorded
  variant;
- `name-cluster@1`: groups of name-like tokens by a French-oriented phonetic key
  and edit distance, used only to gather candidates for a card;
- `alt-reading@1`: disagreements with a comparative glossary run, aligned by
  time.

Rules:
- A suggestion changes nothing until a reviewer accepts it. Accepting writes a
  normal correction whose `origin` names the generator, its version and the
  glossary revision.
- Ambiguous variants, similar spellings and alternative readings are never
  pre-selected.
- Bulk application writes one correction per ticked occurrence, sharing a batch
  ID. It is never a find-and-replace rule, and it can be undone as a batch.

**Glossary use in STT.**
- `initial_prompt` is **not** used on 10-minute windows, because it would claim
  an effect it does not have.
- The glossary reaches STT only through an **opt-in comparative run**: a new,
  separate run with `hotwords`. Its `run.json` records:
  - the glossary revision;
  - the exact hotword string;
  - its token count and whether it was truncated;
  - a note that `initial_prompt` is unused.

  Its output never replaces the base transcript. Disagreements become
  `alt-reading` suggestions.
- Making hotwords the default for new runs, a context-preserving span retry
  (≤ 30 s decodes, where `initial_prompt` does apply), another model, or
  per-region decoding is decided only on evidence from `historia eval`:
  - better name F1 against reviewed gold;
  - a damage rate within the agreed threshold (proposed ≤ 2% of
    reviewer-confirmed lines changed);
  - no stock hallucinations.

LLM-proposed corrections are deferred (Phase 3 or later). If added, they are
another suggestion generator under the same rules.

## Consequences

- The glossary is built by reviewing, with no separate admin task, and it serves
  every later session and the Phase 3+ skills. Because of the mirror, it
  survives restoring an older backup of a session or of the whole Chronicle.
- Two copies can only differ by missing events, never by conflicting ones, since
  events are immutable and merged as a union. A glossary deliberately thrown away
  by restoring a backup comes back on the next open. That is intended, and the
  report says so.
- A wrong variant can produce wrong *suggestions*, but never wrong text without
  a reviewer's action. Removing the variant stops the suggestions.
- STT-side glossary use stays unproven until the checkpoint produces reviewed
  gold. That is deliberate: the pilot showed it changes many correct lines.
- If faster-whisper changes its prompt handling, re-check the scope finding
  above before relying on `initial_prompt`.
