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

## Start here

- `CLAUDE.md` — implementation guardrails, project state, and how to start Phase 1.
- `docs/vision.md` — users, principles, scope, and roadmap.
- `docs/architecture.md` — boundaries, data model, storage, and failure handling.
- `docs/skill-design.md` — staged analysis skills and blind evaluation design.
- `docs/roadmap.md` — overall scope and the seven phases.
- `docs/adr/` — architecture decision records.
- `src/historia/` — deliberately small Python package skeleton.

## Suggested initial stack

The docs assume Python 3.12 for the first spike, a native Windows process, and a
future PySide6 desktop shell. Treat Discord voice receive and the selected STT
backend as replaceable adapters: validate them with a two-speaker test before
committing to concrete libraries.

## Success criterion for the first session

A session counts as captured when durable, independently playable source tracks
exist for every consenting participant. Transcription is valuable but retryable;
missing audio is not.
