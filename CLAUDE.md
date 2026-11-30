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

## Project state (2026-11-25)

Phase 1 is complete and merged into `main` (plan: `docs/plans/phase-1.md`). The
user closed its checkpoint on the strength of the first real session instead of
the scripted two-person gate test. The evidence for each exit gate is in the
plan's "Checkpoint outcome". Phase 2 is complete and merged into `main`
(see "Phase 2 status"). Phase 3 is built on branch `phase-3`; its checkpoint is open
(see "Current phase").

- Stack: uv + Python 3.12 (ADR 0002); Node sidecar for Discord voice receive with
  DAVE (`sidecar/`, ADR 0003); Ogg Opus pass-through, 30 s chunks, shared timeline
  (ADR 0004); local faster-whisper STT (ADR 0005), GPU-only by default with
  NVIDIA's cuBLAS/cuDNN as the `cuda` extra and no silent CPU fallback (ADR 0007);
  transcript lines follow sentences (ADR 0012, replacing ADR 0008's pause
  split); PySide6 window, Chronicles,
  Credential Manager token (ADR 0006).
- Code: `core/` (records, consent, state machine), `storage/` (Chronicles, vault,
  atomic files, session lock), `capture/` (port, timeline, Ogg muxer, sidecar
  supervisor, `DiscordService`), `recording/` (session engine, runner thread,
  recovery), `transcription/` (runs, Whisper adapter, export), `review/` (Phase 2:
  review base, correction journal and fold, effective export, glossary, matching,
  suggestions and name clusters, flags and audit sample, export/deletion),
  `playback/` (span decoding, sounddevice output), `evaluation/` (STT metrics and
  harness), `gui/` (incl. the Review tab), `cli.py`, `verify.py`, `logs.py`.
  `uv run historia` opens the window; subcommands are the CLI.
- Tests: `uv run pytest` (fast), `-m slow` (real Whisper tiny), `-m llm` (real model,
  costs money), `-m live` (real
  Discord with the test bots in the git-ignored `.env`; check them with
  `uv run python scripts/check_discord_setup.py`), `npm test --prefix sidecar`.
- Operator docs: `docs/operator-guide.md`; install: `scripts/install.ps1`.
- First real session (2026-11-21, 4 h 37 min, 5 players, French): captured
  cleanly; transcribed in 59 min (~23× real time).
- Known open items:
  - Undecryptable packets appear only on tracks opened after a rejoin (~1 s per
    rejoin, cause not yet known).
  - The discord.js #11653 workaround is unit-tested only.
  - Exclusion of a present person, a pending late joiner, withdrawal, and bot
    disconnect are tested automatically but not yet with real clients
    (`docs/gate-test.md` covers them).
  - Names are often misheard *confidently*; Phase 2 handles them with name cards,
    the glossary, and reviewed bulk correction.

## Phase 2 status (complete, 2026-11-25)

- Design study: `docs/plans/phase-2-design.md`. Plan (approved) and
  per-increment status: `docs/plans/phase-2.md`. Decisions: ADRs 0009 (review
  overlay), 0010 (glossary and suggestions), 0011 (playback), 0013 (no hints).
- Increments 1–13 are implemented and tested. After the user's first look at the
  real session, the review was refocused (plan: "Revision after the first real
  review"): transcript lines follow sentences (ADR 0012), and the review is a
  pass on proper nouns, led by "Check names" (unknown words from wordfreq,
  two-word mishearings, ADR 0010 amendment). Proofreading every line is not the
  goal.
- The human checkpoint is done (2026-11-25): evidence and open items are in
  `docs/plans/phase-2.md`, "Checkpoint outcome". Transcription is never hinted with
  names (ADR 0013): hinted runs lose 13–38 % of words. Do not re-add hints without a
  new protocol. Names heard as ordinary words are the main name error
  left.
- The real Chronicle has a corrected export at revision 888 (export again after
  further corrections). Still open: 3 name cards.
- The corrected (effective) transcript is the reference for Phase 3+.
- Glossary knowledge survives restoring an earlier backup (per-user mirror,
  union reconcile on open).
- The evaluation (method, scores, rejected alternatives) is in
  `docs/plans/phase-2-hint-evaluation.md`. Its runs are kept in `Documents\Historia
  Evaluation` (transcripts, no audio), which the deletion workflow does not cover.

## Current phase: 3 (discourse classification), awaiting its human checkpoint

Plan, status and checkpoint steps: `docs/plans/phase-3.md`. Decisions: ADR 0014 (one
joint call per window, disjoint windows, five label dimensions), 0015 (provider port,
consent for cloud text, run layout, label overlay) and 0016 (classification runs on a
local model: llama-server or another local OpenAI-compatible server; no paid API).

- Code: `skills/` (provider port, `local_provider`, `llama_server`, `text_consent`,
  `table`, `classify/`; the Anthropic adapter is used only by `eval-discourse
  --provider anthropic`), `evaluation/discourse.py`, `gui/discourse_page.py`,
  `gui/classify_dialog.py`. Tests: `tests/skills/`; `-m llm` calls a real model.
- Classification must not use paid API calls (user, 2026-11-27). Local models live in
  `D:\HistoriaModels` on the development machine (llama.cpp b12818; recommended model
  Qwen 3.6 27B Q4_K_M, skill 1.3.0, results in plan §12.1–12.2). The Classify dialog
  finds installed models and downloads the tested ones (`skills/model_catalog.py`,
  `skills/downloads.py`, `gui/model_download_dialog.py`; ADR 0016 amendment): pinned
  revisions and SHA-256, HTTPS to Hugging Face and GitHub only, never while connected
  to voice. Changing a catalog entry means re-checking its size and checksum. Never send real transcript
  text off the computer without a recorded `model_text_consent`.
- The evaluation is bounded on purpose (plan §6): at most two prompt revisions on
  fixtures and one after the real check, then document what still fails. Changing the
  prompt means bumping `SKILL_VERSION`.
- A model's exchange descriptions and notes are never evidence or input to another call.

Everything built in Phases 1 and 2 stays binding: the consent rules, the evidence
vault, the append-only review overlay, and recording that never depends on STT, an LLM, the GUI, or network access
beyond Discord voice reception.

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
- `skills`: model-provider port, portable prompts plus versioned structured schemas.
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

## Later phases (do not implement before the phase is started)

See `docs/roadmap.md` for scope:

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
