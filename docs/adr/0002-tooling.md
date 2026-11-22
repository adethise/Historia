# 0002 — Tooling: uv, pytest, ruff

- Status: Accepted
- Date: 2026-11-20

## Context

Phase 1 needs a reproducible Windows environment before any capture or STT code.
The machine's only Python was 3.14 from the Microsoft Store. Several Phase 1
dependencies (faster-whisper/CTranslate2, PySide6) are most dependable on 3.12, which
`architecture.md` names as the starting point. The capture sidecar (ADR 0003, pending)
will likely add a Node component.

## Decision

- **Environment manager: uv** (0.13.x, installed with winget). uv provides a
  managed CPython 3.12 per project (`.python-version`), resolves dependencies, and
  commits a `uv.lock` so installs are repeatable. `requires-python` is `>=3.12,<3.13`
  until the native dependencies are proven on a newer minor.
- **Test runner: pytest.** Markers: `live` (needs real Discord bot tokens and a test
  server; opt-in) and `slow` (loads a real STT model). `--strict-markers` rejects
  typos.
- **Linter/formatter: ruff**, including bandit-style `S` rules outside tests.
- **Secret guard:** `tests/test_secrets.py` scans every committable file for
  Discord-token-shaped strings, using the shared pattern in
  `historia.redaction`, which logging will also use.
- **Install:** `scripts/install.ps1` (uv check, `uv python install 3.12`,
  `uv sync`). The Node/sidecar step is added by ADR 0003 if that stack is chosen;
  Node 24 LTS is what this machine has.

## Consequences

- Contributors need uv on PATH; the install script tells them how to get it.
- The 3.12 pin may need raising later; do that with an ADR once wheels are verified.
- On this machine uv could not create its `cpython-3.12` minor-version link
  (a harmless warning); the full-version interpreter path works.
