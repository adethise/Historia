# Architecture decision records

One file per durable decision, named `NNNN-short-title.md`, numbered in order.
An accepted ADR is not rewritten; a later ADR supersedes it and both are marked.

## Index

| # | Title | Status |
|---|---|---|
| 0001 | [Roadmap phases end at human checkpoints](0001-roadmap-phases.md) | Accepted |
| 0002 | [Tooling: uv, pytest, ruff](0002-tooling.md) | Accepted |
| 0003 | [Capture stack: Node sidecar with @discordjs/voice and a receive tap](0003-capture-stack.md) | Accepted |
| 0004 | [Archival format, chunk length, shared timeline, clocks](0004-archival-format-timeline.md) | Accepted (amended by 0003) |
| 0005 | [Local speech-to-text with faster-whisper](0005-local-whisper-stt.md) | Accepted (amended by 0007, 0008) |
| 0006 | [Operator surface (PySide6), Chronicles, and bot-token storage](0006-operator-surface-chronicles.md) | Accepted |
| 0007 | [GPU-only transcription by default; NVIDIA libraries as an extra](0007-gpu-only-transcription.md) | Accepted |
| 0008 | [Transcript lines split at pauses; tuning from the first real session](0008-transcript-lines-and-real-session-tuning.md) | Accepted (line rule replaced by 0012) |
| 0009 | [Review overlay: frozen review base and append-only corrections](0009-review-overlay.md) | Accepted |
| 0010 | [Campaign glossary, suggestions, and glossary use in STT](0010-glossary-and-suggestions.md) | Accepted (use in STT replaced by 0013) |
| 0011 | [Playback of source spans for review](0011-review-playback.md) | Accepted |
| 0012 | [Transcript lines follow sentences](0012-sentence-lines.md) | Accepted |
| 0013 | [Transcription is never hinted with names](0013-transcription-is-not-hinted.md) | Accepted |
| 0014 | [Discourse classification: one joint call per window, five dimensions](0014-discourse-classification.md) | Accepted |
| 0015 | [Model provider, consent for cloud text, and the label overlay](0015-model-provider-and-label-overlay.md) | Accepted (amended by 0016) |
| 0016 | [Classification runs on a local model](0016-local-model-for-classification.md) | Accepted (amended 2026-11-30: model downloads) |

## Decisions Phase 1 must record

- ~~Tooling: environment manager, test runner, linter.~~ (0002)
- ~~Discord capture library and runtime (including DAVE receive support).~~ (0003)
- ~~Archival audio format (source Opus vs. lossless) and chunk length.~~ (0004)
- ~~Shared-timeline strategy for silence gaps and reconnects.~~ (0004)
- ~~STT engine (local vs. cloud) and its consent implications.~~ (0005)
- ~~Operator surface (PySide6 window), Chronicle layout, and bot-token storage.~~ (0006)

## Template

```markdown
# NNNN — Title

- Status: Proposed | Accepted | Superseded by NNNN
- Date: YYYY-MM-DD

## Context

What forces the decision; what was measured or tried.

## Decision

What we will do.

## Consequences

What becomes easier, harder, or riskier; how to revisit.
```
