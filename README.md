# Historia

Historia is a Windows-first, consent-driven TTRPG campaign recorder and historian.

This seed captures the product vision and architectural decisions from the design
conversation while keeping the implementation target intentionally narrow:

1. Manually start and stop a Discord recording.
2. Preserve a separate, timestamped source track for every consenting participant.
3. Keep source recordings even when transcription fails.
4. Produce an exportable, speaker-attributed transcript.

Everything else—including campaign analysis, model comparison, TTS, and screen
capture—comes after the capture and transcription path is dependable.

## Install and run (Windows)

```powershell
winget install --id astral-sh.uv -e
winget install OpenJS.NodeJS.LTS
```

Then double-click **`Historia.cmd`** in Explorer: the first run installs
everything, and later runs open the window directly. (Equivalent from a terminal:
`powershell -ExecutionPolicy Bypass -File scripts\install.ps1`, then
`uv run historia`.)

Then follow `docs/operator-guide.md`. Before the first real session, run the
two-person test in `docs/gate-test.md`.

Developers: `uv run pytest` (fast suite), `uv run pytest -m slow` (real Whisper
model), `uv run pytest -m live` (real Discord; needs the test bots in `.env`),
`npm test --prefix sidecar`.

## Start here

- `CLAUDE.md` — implementation guardrails, project state, and how to start Phase 1.
- `docs/vision.md` — users, principles, scope, and roadmap.
- `docs/architecture.md` — boundaries, data model, storage, and failure handling.
- `docs/skill-design.md` — staged analysis skills and blind evaluation design.
- `docs/roadmap.md` — overall scope and the seven phases.
- `docs/adr/` — architecture decision records.
- `docs/plans/phase-1.md` — the Phase 1 implementation plan.
- `docs/operator-guide.md` — installing and running Historia.
- `docs/gate-test.md` — the scripted two-person Phase 1 checkpoint.
- `src/historia/` — deliberately small Python package skeleton.

## Stack

Python 3.12 (uv), a PySide6 window, a Node sidecar for Discord voice receive with
DAVE encryption (ADR 0003), Ogg Opus pass-through archival (ADR 0004), and local
faster-whisper transcription (ADR 0005). Discord and STT are adapters behind ports.

## Success criterion for the first session

A session counts as captured when durable, independently playable source tracks
exist for every consenting participant. Transcription is valuable but retryable;
missing audio is not.
