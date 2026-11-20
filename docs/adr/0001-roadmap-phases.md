# 0001 — Roadmap phases end at human checkpoints

- Status: Accepted
- Date: 2026-11-20

## Context

`docs/vision.md` lists eight phases (0–7). Splitting capture, recording
reliability, and STT into separate phases front-loads planning overhead and
creates boundaries where no human input is required, which invites project
bloat.

## Decision

Use the seven phases in `docs/roadmap.md`. A phase ends only when progress needs
a human (a multi-person recording test, transcript review, a GM canon ruling, a
routing decision). Capture, reliable recording, and STT form one phase (Phase 1).
Each skill family gets its own phase. Skill infrastructure is not a separate
phase: the first skill is built concretely and the shared contract is extracted
once a second skill exists. Text-to-speech and screen capture are not planned.

## Consequences

- Each phase has one implementation plan in `docs/plans/`, written when the phase
  starts. Internal ordering is the plan's job, not the roadmap's.
- Phase 1 must validate Discord voice receive early inside the phase, since no
  separate spike phase guards it.
- `vision.md`'s roadmap table is superseded by `roadmap.md`; the mapping table in
  `roadmap.md` relates the two.
