# Architecture decision records

One file per durable decision, named `NNNN-short-title.md`, numbered in order.
An accepted ADR is not rewritten; a later ADR supersedes it and both are marked.

## Index

| # | Title | Status |
|---|---|---|
| 0001 | [Roadmap phases end at human checkpoints](0001-roadmap-phases.md) | Accepted |
| 0002 | [Tooling: uv, pytest, ruff](0002-tooling.md) | Accepted |

## Decisions Phase 1 must record

- ~~Tooling: environment manager, test runner, linter.~~ (0002)
- Discord capture library and runtime (including DAVE receive support).
- Archival audio format (source Opus vs. lossless) and chunk length.
- Shared-timeline strategy for silence gaps and reconnects.
- STT engine (local vs. cloud) and its consent implications.
- Operator surface (PySide6 window), Chronicle layout, and bot-token storage.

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
