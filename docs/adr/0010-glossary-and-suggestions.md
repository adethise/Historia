# 0010 — Campaign glossary, suggestions, and glossary use in STT

- Status: Accepted (user approved the Phase 2 plan, 2026-11-22, adding the
  durability requirement below). **Glossary use in STT, `alt-reading@1` and the
  explicit hint lists are replaced by 0013.**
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
- `entry_created {entry_id, canonical, note}` (`kind` until it was dropped; see
  "No categories" below);
- `variant_added {entry_id, variant, ambiguous, origin: {session_id, correction_id | batch_id}}`;
- `variant_removed`, `entry_renamed`, `entry_retired`, `entry_restored`,
  `entry_removed` (see "Removing entries" below).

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
    work. To undo glossary work on purpose, retire or remove the entry, or
    remove the variant, as a new event.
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
resolution is Phase 5). Entries have no category (see "No categories" below).
Participants are never entries, and entries are never speakers.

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
- `similar-spelling@2`: a word, or two neighbouring words of which one is not an
  ordinary word, that sounds like an entry ("vous guipe" for *Vugim*);
- `name-cluster@2`: groups of candidate spellings by a French-oriented phonetic
  key and edit distance, used only to gather candidates for a card (see "The
  noun pass" below);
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

**The noun pass (amended 2026-11-22, after the first real review).** The user
tried the Review tab on the real session and set the goal: the review is not a
re-transcription. Later processing (Phase 3+ skills) can read a sentence with a
few wrong words, but cannot reconstruct a proper noun it never heard: *Bielda*
for Bielna, *tetsuwirm* for tatzlwyrm, *vous guip* for Vugim. So:

- **Candidates come from a word-frequency list.** A spelling is a candidate if
  neither French nor English knows it: Zipf frequency below 1.5 in `wordfreq`,
  whose data is bundled (no network). Such spellings are offered even when heard
  once, in lowercase or not. Measured on the real session, these are 274 spelling
  types (435 words), mostly names and their mishearings, plus a few rare real
  words. Low word confidence is no longer used: it missed names and read as
  random flags.
- **Capitals count less.** Whisper capitalizes the start of each decoded stretch,
  which can fall mid-line once lines follow sentences (ADR 0012). An ordinary word
  counts as a candidate by its capital only if it is written capitalized
  mid-sentence at least as often as in lowercase, and is not a frequent word
  (Zipf ≥ 5: *Je*, *Le*). A card needs an unknown spelling or two spellings that
  differ beyond case: a correctly heard everyday-word name (*Octavia* every time)
  needs nothing fixed.
- **Pre-ticking is stricter.** An occurrence starts ticked only if it is
  capitalized or unknown, *and* is a known spelling of the entry or close to the
  suggested name. A lowercase spelling must also be spelled close, not only sound
  close: *guim* is ticked for Vugim, *attristants* is not ticked for Tristian.
- **A name heard as two words is fixed as a whole.** When a card is applied, each
  occurrence's span grows by a neighbouring word if the two words together sound
  clearly closer to the chosen spelling (`matching.fit_span`): *vous guip* →
  *Vugim*, while *de Wugim* stays *de* + *Vugim*. The card shows the exact words
  each row will replace. The misheard two-word form becomes a variant. An unknown
  word that sounds like an existing entry together with its neighbour gets that
  entry as the card's suggested spelling.
- **Unticked spellings may come back as their own card.** A spelling unticked on a
  card is rejected for that entry and never offered as it again. If no dictionary
  knows it, it can still be a different name, so it may get a card of its own.
- **The correction flow learns lowercase names too.** The "add to glossary" offer
  appears when the new spelling is not an ordinary word
  (*tetsuwirm* → *tatzlwyrm*), not only when it is capitalized. Only the
  corrected text decides (amended 2026-11-23): an unknown misheard form
  replaced by ordinary words (*à la garnière* → *le gardien*) is an ordinary
  fix, and a removed word offers nothing. The
  "ordinary word" mark is proposed only for a lowercase misheard form made of
  ordinary words (*marathon*), not for *vous guip*.

**Odd words and "Fix line" (amended 2026-11-22).** Partway through the real
review, 128 of the 152 remaining cards had been heard only once. Dropping
one-off words would lose names heard once, which are exactly what later
processing cannot recover (*Jaetal*, *Arim*, *Bielda*). Each card is now either a
**likely name** or an **odd word**:
- **Likely names:** cards heard more than once, capitalized mid-sentence at least
  once, matching a glossary entry, or sounding like one (the glossary hint).
- **Odd words:** everything else, which means lowercase (or capitalized only at a
  sentence start), heard once, and matching nothing. Measured: 63 likely names,
  89 odd words, and the odd words were nearly all misheard ordinary words.
- Only likely names count on "Check names (N)" and are highlighted in lines. Odd
  words are listed together, all ticked, and one click records the ticked ones
  as "not a name". That is one glossary write and one review write, and the
  transcript is not changed. A lowercase name heard once lands among the odd
  words, so the reviewer scans the list before clearing it.
- **Fix line** on a card opens the row's line in the editor, for a fix that is
  not a name swap. It is an ordinary text correction, and the cards are rebuilt
  after it is saved.

**Removing entries (amended 2026-11-22).** Retiring keeps an entry listed and
restorable, which clutters the glossary with names added by mistake. The
reviewer can now **remove** an entry. Removal is an `entry_removed` event, not a
file edit: the Chronicle copy and the per-user mirror merge by union, so deleted
lines would come back on the next open.
- **Fold:** the entry, its variants and the "not this name" rejections tied to
  it disappear. Later events on a removed entry, merged from a copy that had not
  seen the removal, are ignored without a problem report. Global "not a name"
  rejections stay.
- **After removal:** its spelling can be added again, and its spellings can
  come back as name candidates.
- **Transcripts:** corrections it already made stay (the review overlay is
  separate). They are undone from the line's history.
- **Restoring a backup:** a backup taken before the removal does not bring the
  entry back, because the mirror restores the removal event.

**Explicit hint lists and the checkpoint evaluation (amended 2026-11-23).**
- **Explicit lists.** `historia transcribe --hotwords "A, B"` (and `historia eval
  stt --hotwords`) make a comparison run hinted with an explicit list. The run
  records the list (`source.explicit_list`). The glossary is neither read nor
  changed.
- **Why not edit a copy's glossary instead.** A copy of a Chronicle shares the
  per-user glossary mirror, so removals made in the copy would reach the real
  glossary.
- **The first round settled one point.** The full glossary must not hint the
  first transcription: 11 of 449 re-transcribed lines became subtitle credits.
- **The rest is left to a fixed protocol.** Whether a short list (the player
  characters) should hint the transcription, or names should be taken from a
  hinted run as suggestions, is decided by
  `docs/plans/phase-2-hint-evaluation.md`. That protocol uses whole-session runs,
  a stratified listening sample and rules fixed in advance.

**No categories (amended 2026-11-22).** Entries no longer have a kind
(character, place, creature…). Nothing used it: not suggestions, pre-ticking,
matching, glossary hints, nor STT hotwords. It added a decision to every name
card, and a wrong choice could not be changed. It also contradicted the rule
above: an entry is a spelling, while a category describes an entity, and one
spelling can name different things (*Warg* as a creature and as a character).
Phase 5 resolves entities from context and will give them categories itself.
- New `entry_created` events have no `kind`. Older events keep theirs
  (append-only); it is read and ignored, so existing glossaries, mirrors and
  exports load unchanged.
- The name card, the "add to glossary" offer and the glossary panel no longer
  show it.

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
- The noun pass depends on `wordfreq` (about 57 MB of bundled data, Apache-2.0).
  A real rare word is asked about once; **Not a name** remembers the answer in
  every session. The 1.5 threshold was set from the real session's counts, not
  from reviewed gold: revisit it after the checkpoint.
- Real session: 189 name cards (683 occurrences), computed in about 1.2 s. The
  largest cards are real names with up to 13 spellings (*Vugim, Wugim, Vouguim,
  guim…*).
