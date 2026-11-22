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

Phase 1 is implemented on branch `phase-1` (plan: `docs/plans/phase-1.md`,
increments 1–12 done) and is waiting at its human checkpoint: the two-person gate
test in `docs/gate-test.md`, then a first real session.

- Stack: uv + Python 3.12 (ADR 0002); Node sidecar for Discord voice receive with
  DAVE (`sidecar/`, ADR 0003); Ogg Opus pass-through, 30 s chunks, shared timeline
  (ADR 0004); local faster-whisper STT (ADR 0005), GPU-only by default with
  NVIDIA's cuBLAS/cuDNN as the `cuda` extra and no silent CPU fallback (ADR 0007);
  PySide6 window, Chronicles, Credential Manager token (ADR 0006).
- Code: `core/` (records, consent, state machine), `storage/` (Chronicles, vault,
  atomic files, session lock), `capture/` (port, timeline, Ogg muxer, sidecar
  supervisor, `DiscordService`), `recording/` (session engine, runner thread,
  recovery), `transcription/` (runs, Whisper adapter, export), `gui/`, `cli.py`,
  `verify.py`, `logs.py`. `uv run historia` opens the window; subcommands are the
  CLI.
- Tests: `uv run pytest` (fast), `-m slow` (real Whisper tiny), `-m live` (real
  Discord with the test bots in the git-ignored `.env`; check them with
  `uv run python scripts/check_discord_setup.py`), `npm test --prefix sidecar`.
- Operator docs: `docs/operator-guide.md`; install: `scripts/install.ps1`.
- Known open items: the discord.js #11653 workaround is unit-tested only; real
  desktop clients (vs. bots) are validated by the gate test. First real session
  (2026-11-21, 4 h 37 min, 5 players, French) captured cleanly and transcribed in
  59 min (~23× real time); transcript lines are now split at pauses (ADR 0008).
  Undecryptable packets appeared only on tracks opened after a rejoin (~1 s per
  rejoin, cause not yet known).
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
