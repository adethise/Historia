# CLAUDE.md — Historia project instructions

## Purpose

Historia is a Windows-first desktop application that records a TTRPG session from
Discord—with the informed consent of every recorded participant—then creates a
durable, speaker-attributed transcript. Later phases can turn that evidence into
campaign history and analysis.

The design documents are context and constraints, not an instruction to build the
whole roadmap at once.

## Where to find things

- `docs/roadmap.md` — the seven phases, their scope, human checkpoints, and exit
  criteria. Phases end only when a human is needed; do not split them further.
- `docs/architecture.md` — boundaries, records, state machine, on-disk layout,
  failure handling. Binding for Phase 1.
- `docs/vision.md` — principles and MVP acceptance scenarios.
- `docs/skill-design.md` — context for Phases 3–7 only.
- `docs/adr/` — architecture decision records. Read the index before changing a
  durable decision.
- `docs/plans/` — one implementation plan per phase (created by the agent that
  starts the phase).

## Project state (2026-11-20)

The repository holds design documents, an ADR index, and an empty Python 3.12
package skeleton under `src/historia/` (`core`, `capture`, `storage`,
`transcription`, plus deferred `skills` and `evaluation`). Phase 1 has started on
branch `phase-1`: the plan is `docs/plans/phase-1.md` (approved). Tooling is in
place (ADR 0002: uv + Python 3.12, pytest, ruff; run `uv run pytest`), with a
repository token-leak test. Increments 3–6 are done without Discord: core records
and state machine (`core/`), Chronicles and the evidence vault (`storage/`), the
shared timeline and Ogg Opus chunker (`capture/`, ADR 0004), and the recording
engine (`recording/session.py`) tested against a fake capture source. There are
no runtime dependencies (PyAV/numpy are dev-only for tests). `app.py` is a
placeholder composition root. Increment 2 (the capture spike) is done: DAVE
per-user receive works on Windows through a Node sidecar (`sidecar/`, ADR 0003)
with a receive tap (`sidecar/src/receive.mjs`, `npm test --prefix sidecar`). The
Discord test setup (recorder + two emitter bots) lives in the git-ignored `.env`;
check it with `uv run python scripts/check_discord_setup.py`. Increment 7 is
done: the sidecar protocol (`sidecar/src/main.mjs`), the Python supervisor and
`DiscordService` (`capture/sidecar.py`, `capture/discord.py`), the engine thread
(`recording/runner.py`), keyring token storage, and a headless CLI (`historia
token|chronicle|discord|record`). A live end-to-end test with the emitter bots runs
with `uv run pytest -m live` (excluded by default). Increment 8 is done: startup
recovery (`recording/recovery.py`, `historia recover`) with a cross-process
session lock (`storage/lock.py`), tested by killing a recorder process mid-chunk.
Increment 9 is done: local STT (ADR 0005, `transcription/`, `historia
transcribe`) with raw-first runs, retries, and abandoned-run reconciliation; the
real-model test runs with `uv run pytest -m slow` (downloads Whisper tiny).
Increment 10 is done: transcript assembly and export (`transcription/export.py`,
written after every completed run and rebuildable with `historia export`) to
`transcript/segments.jsonl` and `transcript/transcript.md`. Increment 11 is
done: the PySide6 window (`gui/`, ADR 0006; `uv run historia` with no arguments)
with the Chronicle picker, Discord setup wizard, record screen, and Sessions tab,
tested offscreen in `tests/gui`. Next: increment 12 (install script, log redaction,
operator guide, scripted two-person gate test), then the human checkpoint.

## Starting Phase 1

1. Write `docs/plans/phase-1.md`: the implementation plan for Phase 1 in
   `docs/roadmap.md`, ordered as small verifiable increments, each naming the
   audio-loss or misattribution failure mode it guards against and its test.
   Present the plan to the user before implementing.
2. Set up tooling (environment manager, test runner, linter) and record the
   choice in an ADR.
3. Validate Discord per-user voice receive on Windows before building anything
   that depends on it. Check library support for receive and for Discord's voice
   end-to-end encryption (DAVE); a Node `@discordjs/voice` sidecar running as a
   native Windows process is the documented fallback. Record the stack, archival
   audio format, chunk length, and timeline/silence strategy in ADRs.
4. Build the rest of Phase 1 behind the ports in `architecture.md`. The
   developer can self-test with two Discord accounts; the phase ends at the
   two-person gate test and the first real session, which need the user.

## Current phase: Phase 1 — capture and transcription

Implement only the shortest dependable path to:

1. Connect a bot to a user-selected Discord voice channel.
2. Require an explicit session name and a consent decision for every participant.
3. Start and stop recording only through a deliberate user action.
4. Write each consenting participant to an independent source audio track.
5. Preserve Discord user ID, display name snapshot, UTC time, monotonic offset,
   join/leave intervals, and track/chunk identity.
6. Finalize recordings safely on normal stop, participant disconnect, bot
   disconnect, or application shutdown.
7. Transcribe saved tracks after capture and merge them into a timestamp-ordered,
   speaker-attributed transcript.
8. Export machine-readable JSONL and readable Markdown.

Do not make the survival of source audio depend on STT, an LLM, the GUI, or network
access beyond Discord voice reception.

## Phase 1 exit gates

Before a real session, demonstrate all of the following with at least two people
(this is the Phase 1 human checkpoint; prepare a scripted test for the user to run):

- Both speakers produce separate, playable files.
- Overlapping speech is preserved on both tracks.
- Track timestamps align closely enough to merge transcript segments.
- A late join and reconnect create traceable intervals without overwriting data.
- Killing STT leaves all source audio intact and retryable.
- Stopping a session produces a complete manifest and an explicit terminal state.

Prefer a small CLI or minimal native control window over a polished GUI. Do not
allow visual design work to delay the recording test.

## Hard product rules

- Windows is the primary development and runtime environment. Do not introduce a
  WSL service boundary unless a measured dependency limitation justifies it.
- Never auto-record on startup, auto-join, or silently record a new participant.
- Do not record a participant until their consent state is affirmative. If consent
  is withdrawn, close their active track promptly and record the transition.
- Raw/source audio and raw STT output are immutable evidence. Corrections and later
  interpretations are additive records linked to source spans.
- Use stable identifiers internally; names are display snapshots and may change.
- Write incrementally and atomically. A crash must lose at most a bounded chunk,
  not the entire session.
- Keep secrets out of source, manifests, transcripts, logs, fixtures, and commits.
- Log state transitions and errors without logging tokens or unnecessary private
  speech content.

## Architecture boundaries

Keep core models independent of Discord, STT, GUI, storage, and model providers.
Define ports/protocols first, then adapters. Important boundaries are:

- `capture`: Discord voice reception and per-speaker chunking.
- `storage`: manifests, atomic writes, integrity metadata, and lookup.
- `transcription`: provider-independent STT request/result types.
- `skills`: later, portable prompts plus versioned structured schemas.
- `evaluation`: later, blinded cross-provider comparisons.

Avoid a generic framework until two concrete implementations prove the abstraction.

## Data and provenance

Every derived item must be traceable to evidence:

`session -> participant interval -> audio chunk -> transcript segment -> source span
-> extracted claim/event/note -> correction`

Use UTC ISO-8601 timestamps for interchange and monotonic offsets for ordering
within a recording. Never rely on display names as keys. Version schemas and skill
definitions. Record provider, model, parameters, prompt/schema version, input IDs,
start/end time, status, and cost/usage when available for each derived run.

## Later phases (do not implement during Phase 1)

See `docs/roadmap.md` for scope:

- Phase 2: review, source playback, and the correction overlay.
- Phase 3: relevance and IC/OOC classification.
- Phase 4: claims and canon.
- Phase 5: events, characters, notes, character histories, and search.
- Phase 6: spotlight balance and longitudinal consistency.
- Phase 7: Opus versus GPT blind evaluation and per-skill routing.
- Not planned: text-to-speech, screen capture, or OCR.

Interfaces may leave clean seams for these phases, but speculative code for them is
out of scope.

## Working style

For each change:

1. State the smallest verifiable outcome.
2. Identify the failure mode that could destroy or misattribute audio.
3. Add or update a focused test.
4. Run the relevant tests and report the exact result.
5. Update an architecture decision record in `docs/adr/` if a durable design
   choice changes.

When uncertain, preserve evidence and make the operation retryable.

## Repository conventions

- Git repository, default branch `main`.
- Commit small working increments with passing tests. Never commit `data/`,
  `.env`, real session audio, real transcripts, or anything containing a token;
  `.gitignore` covers the defaults but is not a substitute for checking.
- Test fixtures are synthetic or explicitly permission-cleared, and live under
  `tests/fixtures/`.
- When a phase finishes, update the "Project state" and "Current phase" sections
  above and the roadmap if scope changed.
