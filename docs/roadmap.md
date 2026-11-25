# Historia roadmap: scope and phases

This document divides the whole Historia product into a small number of broad
phases. Each phase gets its own implementation plan when its turn comes; this
document holds only scope, ordering, and where each phase ends.

**Phase boundary rule.** A phase ends only when progress needs a human: people
in a voice channel, a reviewer checking output, a GM ruling on canon, or a
decision only the group can make. Everything that can be built and tested
without a person belongs inside a phase, not in a phase of its own. Within a
phase, the order of work is decided by that phase's plan.

Sources: `CLAUDE.md`, `docs/vision.md`, `docs/architecture.md`,
`docs/skill-design.md`.

## 1. Overall scope

Historia is a local-first, Windows-native companion for TTRPG groups. With every
recorded participant's explicit consent it:

1. Records a Discord voice session as independent per-participant source tracks.
2. Transcribes them into a speaker-attributed, timestamp-ordered transcript.
3. Lets humans review and correct that evidence without destroying it.
4. Interprets reviewed transcripts with versioned, provider-neutral skills:
   relevance and IC/OOC, claims and canon, events and characters.
5. Builds source-linked campaign memory: notes, character histories, search.
6. Analyzes the campaign over time: spotlight balance and canon consistency.
7. Chooses a model per skill through blinded Opus/GPT evaluation.

### Invariants for every phase

These come from `CLAUDE.md`. Each phase plan must respect them; they are not
re-planned per phase.

- No auto-record, auto-join, or silent recording; consent is per participant and
  per session, withdrawal closes the track and is audited.
- Source audio and raw STT/model output are immutable; corrections and
  interpretations are additive and source-linked.
- Source audio never depends on STT, an LLM, the GUI, or network access beyond
  Discord voice reception. A crash loses at most one bounded chunk.
- Provenance chain: `session → participant interval → audio chunk → transcript
  segment → source span → claim/event/note → correction`.
- Stable IDs as keys, never display names; UTC ISO-8601 plus monotonic offsets.
- No secrets or real session content in source, logs, fixtures, or commits.
- Core models independent of Discord, STT, GUI, storage, and model providers. No
  generic framework until two concrete implementations prove it.

### Not planned

Text-to-speech, screen capture/OCR/VTT observation, always-on recording,
autonomous canon changes, player ranking. Revisit only from demonstrated need,
with an ADR; any adoption becomes a new phase.

### Current state (2026-11-25)

Phase 1 is complete and merged into `main`. Its checkpoint was closed on the
strength of a real 4½-hour, five-person session, instead of the scripted
two-person gate test (evidence: `docs/plans/phase-1.md`, "Checkpoint outcome").
Phase 2 is complete and merged into `main`: the real session was reviewed and
exported, and the evaluation it fed is closed (`docs/plans/phase-2.md`, "Checkpoint
outcome"). Phase 3 is in progress on branch `phase-3` (`docs/plans/phase-3.md`).
See `CLAUDE.md`.

## 2. Phase overview

| # | Phase | Ends when a human must… |
|---|---|---|
| 1 | Capture and transcription | run the two-person gate test and a real session |
| 2 | Review and correction | review and correct real transcripts |
| 3 | Relevance and IC/OOC skill | judge classification output on real and fixture transcripts |
| 4 | Claims and canon skill | rule on canon as GM |
| 5 | Events, characters, and campaign memory | read the generated notes and approve rebuilds |
| 6 | Spotlight and consistency | review cross-session reports after several sessions |
| 7 | Cross-provider evaluation | make the per-skill routing decision |

Phases are sequential. Phase 6 also waits on calendar time: it needs several
reviewed sessions to exist.

## 3. Phases

### Phase 1 — Capture and transcription

**Goal.** The complete MVP: record consenting participants from Discord to
durable, independent tracks and turn them into an exported, speaker-attributed
transcript, ready for a real session.

**Scope.**
- Repository groundwork: git, tooling, tests, ADR directory, secret handling for
  the bot token.
- Discord voice receive on Windows, validated first because it decides the stack.
  The developer can self-test with two accounts before involving other people.
- Core records and the session state machine (`Draft → Connected → Ready →
  Recording → Finalizing → Captured | Interrupted → Transcribing → Transcribed |
  TranscriptionFailed`).
- Consent roster, late joiners unrecorded, withdrawal, `audit.jsonl`.
- Evidence vault: bounded atomic chunks, manifest, checksums, recovery of
  interrupted sessions on restart.
- Finalization on stop, participant disconnect, bot disconnect, shutdown, and
  write failure.
- Post-capture STT behind a port: raw responses saved first, retryable runs,
  timestamps aligned to session offsets, speakers merged with overlap kept.
- `segments.jsonl` and `transcript.md` exports.
- A PySide6 control window with unmistakable recording state (user request,
  ADR 0006): Chronicle picker, Discord setup wizard with live server and channel
  lists, consent roster, Sessions tab; plus a headless CLI. Logs without tokens or
  speech content; simple install and an operator guide.
- Chronicles: one folder per campaign holding its sessions (moved forward from
  Phase 2's "grouping sessions into campaigns").

**Human checkpoint.** At least two people run the scripted gate test, then a
real session is recorded.

**Exit criteria.** All six Phase 1 exit gates in `CLAUDE.md` and the six MVP
acceptance scenarios in `vision.md` are demonstrated with evidence; a real
multi-hour session is captured and transcribed (or left retryable).

**Key decisions and risks.**
- Capture library: receive support and Discord's voice encryption (DAVE) must be
  verified, and a Node `@discordjs/voice` sidecar is a fallback (native process,
  not WSL).
- Discord sends no packets during silence, so the recorder must place audio on a
  shared timeline by design.
- Archival format (source Opus vs. lossless) and local vs. cloud STT. Cloud
  upload is a consent decision for the group.

### Phase 2 — Review and correction

**Goal.** Make transcripts trustworthy enough to feed interpretation: a reviewer
can hear the source behind any line and correct it without losing the original.

**Scope.**
- Desktop review shell (PySide6 direction, confirmed by ADR).
- Session browser, transcript view, playback of a selected span from the source
  track.
- Append-only correction overlay for text, speaker, time bounds, and names, with
  author, reason, superseded value, and source span.
- Effective-transcript view and re-export with originals still visible.
- Campaign glossary that grows out of review, not as a separate admin task: when
  a reviewer corrects a name (Sérine → Seryn), the correction interface offers to
  add the corrected form to the glossary in the same action, keeping the misheard
  form as a known variant. The glossary feeds review suggestions and later skills, and
  never rewrites raw output. (Hinting STT with it was measured and rejected, ADR 0013.)
- Export and delete workflows that list every affected artifact before running
  (Chronicles already group sessions by campaign since Phase 1).
- Optional SQLite index, rebuildable from files.

**Human checkpoint.** Reviewers correct the real Phase 1 sessions. The corrected
transcripts are the input for Phase 3, and permission-cleared excerpts or
synthetic equivalents seed the skill fixtures.

**Exit criteria.** Real sessions are corrected for names and speakers, re-exports
reflect the corrections, raw segments remain intact and linked, and the glossary
for those sessions was built from the correction flow.

### Phase 3 — Relevance and IC/OOC skill

**Goal.** First interpretive skill: label each transcript span by topic (relevance
depends on the consumer, ADR 0014),
discourse mode (IC/OOC/narration), speech act, and fictional status, so each
later skill can select the material it needs without anything being deleted.

**Scope.**
- Model-provider port with one adapter.
- The skill built concretely: versioned prompt, input/output schemas, schema
  validation, full run provenance (input IDs, correction revision, provider,
  model, parameters, prompt hash, usage, raw output), failed runs kept and
  excluded.
- Labels joined to transcript segments by ID. Labels describe material; they do
  not gate it. Relevance depends on the consumer: rules talk may be noise for a
  narrative recap but explain why a character adopted a strategy; an OOC joke is
  not canon but may be a memorable quote. Each downstream skill declares in its
  input contract which labels it selects, and no single label excludes a span
  from every skill.
- Synthetic fixtures with gold labels: sarcasm, cross-talk, a joke about killing
  an NPC, rules talk using character names, an unaccepted proposal, a key
  decision buried in chatter. A regression suite runs them.
- Review view for labels with correction through the overlay.

**Human checkpoint.** A reviewer judges labels on real sessions and fixtures and
corrects mistakes.

**Exit criteria.** Fixture regression passes at a threshold the group agrees on;
labels on real sessions are reviewed and corrected.

### Phase 4 — Claims and canon skill

**Goal.** Extract atomic claims and assess canon separately, so jokes,
proposals, and rumors never silently become campaign history.

**Scope.**
- Claim extraction (subject, predicate, value, time scope, modality, speaker,
  supporting spans) from relevant spans.
- Canon assessment with explicit basis: confirmed, provisional, proposed, rumor,
  contradicted, non-canon, uncertain. Conflicts return competing claim IDs and a
  review flag instead of a guess.
- Campaign-configurable canon policy (GM authority, confirmed corrections).
- This is the second skill: extract the shared skill contract and runner from
  Phases 3 and 4 now, not earlier.
- Fixtures: IC lie vs. OOC fact, hypothetical vs. chosen action, GM retcon.
- Canon review queue: nothing becomes effective canon without human approval.
  A five-hour session can yield hundreds of claims, so the queue must make review
  cheaper than note-taking: claims grouped by scene, entity, or thread; batch
  approval of coherent, unambiguous groups; ambiguous, conflicting, and
  low-confidence claims surfaced first with their competing evidence. Unreviewed
  claims stay visibly provisional instead of blocking later phases.

**Human checkpoint.** The GM rules on the canon queue for real sessions.

**Exit criteria.** Every claim cites source spans or says "insufficient
evidence"; fixtures pass; real sessions have a GM-approved canon set; GM review
time for a full real session is measured and judged acceptable against writing
notes by hand.

**Key risk.** Review burden. If approval costs more than conventional notes,
Historia fails its purpose regardless of extraction quality.

### Phase 5 — Events, characters, and campaign memory

**Goal.** Turn approved claims into the campaign record the group reads: events,
characters, threads, session notes, character histories, and source-linked
search.

**Scope.**
- Focused extraction skills: events, character observations, entities and
  aliases (no premature merging), threads (opened/advanced/resolved), decisions.
- Interpretations alongside facts: evidence-backed interpretations (a character
  growing protective of another, though neither player nor GM has said so) are
  first-class records, typed as interpretation, citing their supporting spans and
  carrying confidence. They are never promoted to canon by accumulation, and
  notes and histories always show them as distinct from canon.
- Projections built only from cited records: session chronology, recap, canon
  changes, character histories, NPC/place/item/faction updates, open hooks,
  memorable quotes.
- Search where every hit and note sentence links to transcript spans and
  playable audio.
- Correction propagation: show affected records, rebuild only approved scope,
  keep prior revisions.

**Human checkpoint.** The group reads notes for real sessions, traces doubtful
sentences to source, corrects them, and approves the resulting rebuilds.

**Exit criteria.** Every note sentence reaches its supporting audio; readers can
tell canon from interpretation at a glance; a correction produces a scoped,
approved rebuild with old revisions still inspectable.

### Phase 6 — Spotlight and consistency

**Goal.** Cautious cross-session insight once several sessions exist.

**Scope.**
- Spotlight as an editorial concern, not a performance metric: its purpose is to
  help the group remember everyone's contributions and notice whose threads have
  gone quiet, never to evaluate how well anyone roleplays. Transparent signals
  first (duration, turns, character-focused scenes, initiated actions, accepted
  ideas, key outcomes, attribution uncertainty), then an explanatory skill;
  trends and caveats, no scores, no rankings.
- Consistency: new claims against effective canon, temporal and
  correction-aware; relationship labels, candidate explanations, review flags.
- Fixtures for quiet-but-decisive contributions and cross-session conflicts.

**Human checkpoint.** The group reviews reports over several sessions and
decides whether they help or mislead.

**Exit criteria.** A quiet player's decisive contribution stays visible; logistics
talk does not dominate; reports contain no per-player scores or rankings and the
group reads them as memory, not evaluation; conflicts cite exact claim IDs and are never resolved by
assertion.

### Phase 7 — Cross-provider evaluation and routing

**Goal.** Choose a model per skill and skill version from evidence.

**Scope.**
- Second provider adapter so Opus and GPT run identical inputs.
- Blinded harness: metadata stripped, random A/B, order-reversed repeats, Opus
  judge, GPT judge, human gold reference.
- Rubric scores with hard disqualifiers; records of quality, latency, cost,
  failure rate, schema compliance, and correction burden.
- Per-skill routing configuration with rollback.

**Human checkpoint.** Humans adjudicate disputed judgments and record a routing
decision per skill.

**Exit criteria.** Each production skill has a recorded routing decision backed
by a representative, order-stable dataset, with the previous configuration
available for rollback.

## 4. Mapping to `vision.md` roadmap

| `vision.md` | This roadmap |
|---|---|
| 0 Capture spike, 1 Reliable recorder, 2 STT | Phase 1 |
| 3 Review | Phase 2 |
| 4 Skills | Phases 3, 4, and the extraction part of 5 (one phase per skill family) |
| 5 Campaign memory | Phase 5 |
| — (vision "Later" list) | Phase 6 |
| 6 Evaluation | Phase 7 |
| 7 Optional inputs/outputs | Not planned; revisit from demonstrated need |
