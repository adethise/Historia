# Historia vision

## Product statement

Historia is a local-first companion for TTRPG groups. With every participant's
consent, it records a Discord voice session, preserves independently attributable
source audio, produces a timestamped transcript, and eventually converts that
evidence into a transparent campaign history.

Historia is not intended to replace the GM's judgment. It should behave like a
careful historian: distinguish evidence from interpretation, expose uncertainty,
and make every important conclusion easy to trace and correct.

## Why it exists

Long campaigns generate more information than a group can reliably remember:
decisions, NPC promises, character revelations, unresolved hooks, recurring names,
and small contributions from quieter players. Notes are useful but selective, and
ordinary meeting summaries often mistake table jokes or hypothetical plans for
events that actually entered the fiction.

Historia addresses two separate needs:

- **Durable memory:** preserve what was said, by whom, and when.
- **Careful interpretation:** build campaign records without silently promoting
  speculation, jokes, or proposed actions into canon.

The durable-memory layer must work before the interpretive layer is trusted.

## Product principles

### Consent is a runtime state

Recording is manually controlled and visible. Consent is collected for the current
session, per participant, before their audio is stored. Joining a recorded channel
does not imply consent. A late joiner begins unrecorded; withdrawal stops future
capture for that person and is written to the audit trail.

The group should agree on retention, access, and deletion outside the software as
well. Historia should support that agreement, not pretend that a checkbox replaces
it.

### Source evidence outlives derived output

Source recordings are the most valuable and least recoverable artifact. They are
saved independently of STT. If transcription or analysis fails, Historia can retry
tomorrow. If capture fails, the session is gone.

Raw audio, raw STT responses, and transcript segments remain immutable. Improved
transcripts, spelling fixes, canon decisions, and user corrections are additive
layers with provenance.

### Attribution is structural

Discord supplies participant identity at capture time, so Historia should keep
separate audio tracks rather than infer speakers from a mixed recording. Stable
participant IDs, timestamps, join/leave intervals, and chunk IDs accompany the
audio throughout the system.

### Claims are not automatically canon

Historia must distinguish at least:

- Out-of-character discussion and unrelated table talk.
- Rules/mechanics conversation.
- Hypothetical or proposed in-fiction actions.
- In-character speech.
- Described events that occurred in the fiction.
- Uncertain or contradicted claims.
- GM- or user-confirmed canon.

When evidence is ambiguous, preserving ambiguity is better than inventing certainty.

### Corrections are source-linked and non-destructive

A user can correct a fantasy name, speaker, event, or canon state without rewriting
history. Each correction records its author, time, reason, superseded value, and
the precise audio/transcript source span. Rebuilding downstream notes should use
the correction overlay while retaining the original output.

### Fairness includes quiet contributions

Long speaking time is not the same as narrative impact. Future spotlight analysis
should measure several signals—turns, duration, initiated decisions, accepted
ideas, key actions, and character-focused scenes—and always show its method and
uncertainty. It should inform the group, not score or shame players.

### Portable skills, evidence-backed model choice

Historia's analysis skills are application components, not Claude Code skills.
Prompts, input contracts, and output schemas are provider-neutral and versioned.
Anthropic Opus and OpenAI GPT can run the same skill; blinded evaluation chooses a
preferred model per skill rather than declaring a universal winner.

## Scope

### MVP: capture and transcription

- Native Windows execution.
- Manual Discord connect, record, stop, and finalize controls.
- Session roster with explicit consent state.
- Separate durable audio per consenting participant.
- Stable identity and wall-clock plus monotonic timestamps.
- Restart-safe manifests and bounded-loss chunk writes.
- Post-session STT with retries.
- Speaker-attributed JSONL and Markdown transcript exports.
- A two-speaker preflight test, including overlap and reconnect behavior.

### Next: trustworthy campaign memory

- Transcript review and source audio playback from a selected span.
- Correct names, speaker attribution, text, and canon state without destroying raw
  evidence.
- Staged IC/OOC relevance, claims, canon, event, and character extraction.
- Session notes and searchable campaign history with citations.

### Later: longitudinal assistance

- Character timelines and unresolved threads.
- Spotlight balance trends using transparent, multi-signal metrics.
- Consistency checks across prior canon and new claims.
- Blind cross-provider evaluation, regression suites, and per-skill model routing.

### Explicitly deferred

- Text-to-speech.
- Screen capture, OCR, or virtual-tabletop observation.
- Automatic always-on recording.
- Autonomous canon changes without human review.
- A polished desktop experience before the capture path is proven.

## Roadmap and exit criteria

> Superseded by `docs/roadmap.md` (ADR 0001), which regroups these into seven
> phases that end at human checkpoints. Kept for the original exit criteria.

| Phase | Goal | Exit criterion |
|---|---|---|
| 0 | Capture spike | Two participants, separate playable tracks, overlap and reconnect tested |
| 1 | Reliable recorder | Crash-bounded chunking, manifest finalization, integrity checks, consent audit |
| 2 | STT | Retryable per-track transcription and correctly merged speaker transcript |
| 3 | Review | Source playback, corrections, re-export, and provenance UI |
| 4 | Skills | Staged extraction with schemas, citations, uncertainty, and regression fixtures |
| 5 | Campaign memory | Searchable notes, events, characters, hooks, and correction propagation |
| 6 | Evaluation | Blind Opus/GPT trials, reversed ordering, human gold set, per-skill routing |
| 7 | Optional inputs/outputs | Reassess TTS and screen capture from demonstrated user need |

## MVP acceptance scenarios

1. The operator cannot start until every current participant is marked consented or
   explicitly excluded; excluded users produce no stored audio.
2. Two people speak at once and both individual recordings remain intelligible.
3. A participant disconnects and returns; Historia creates traceable intervals and
   does not overwrite the first recording.
4. The STT process crashes; reopening the session shows intact audio and allows a
   retry.
5. The app or Discord connection fails; completed chunks remain playable and the
   manifest reports an interrupted rather than falsely complete session.
6. The exported transcript can identify speaker, start/end time, source track, and
   source chunk for every segment.

## Non-goals and cautions

Historia is not a covert recorder, a player-performance ranking system, a source of
legal advice about recording, or an oracle for campaign canon. The operator remains
responsible for applicable law, Discord policies, group consent, data security, and
final interpretation.
