# 0006 — Operator surface (PySide6), Chronicles, and bot-token storage

- Status: Accepted
- Date: 2026-11-20

## Context

The user asked for a GUI rather than a CLI, for campaigns to be kept in separate,
evocatively named repositories, and for Discord to be easy to connect, ideally
choosing the server from a populated list. CLAUDE.md requires that the GUI never be
what keeps source audio alive and that visual polish not delay the recording test.
Discord only lets a bot see servers it has been invited to, and a bot token cannot
be shipped inside a local app.

## Decision

- **PySide6 Essentials 6.12** (Qt Widgets only; no WebEngine) for a native
  Windows window. `historia` with no arguments opens it; subcommands run the
  headless CLI.
- **Chronicles.** A Chronicle is a user-chosen folder (`chronicle.json` +
  `sessions/`) holding one campaign. The window opens on a Chronicle picker (new,
  open, recent). Recent Chronicles and the last server and channel live in
  `%APPDATA%\Historia\settings.json`, which holds conveniences only.
- **Discord setup wizard.** Each group creates its own bot once. The wizard:
  - links to the Developer Portal and lists the steps;
  - checks the pasted token through the sidecar before saving it;
  - shows a one-click invite link (scope `bot`, View Channel + Connect only);
  - waits until the bot appears in a server.

  After that, the server and voice-channel dropdowns fill in live. Channels the bot
  can't join are shown but disabled.
- **Token storage:** Windows Credential Manager via `keyring` (`HISTORIA_BOT_TOKEN`
  overrides it for automation). The token reaches the sidecar only on stdin.
- **Threading:**
  - the GUI posts work to the engine thread (`SessionRunner`) and receives
    status through queued signals;
  - Discord calls, finalization, and recovery run on a worker pool;
  - transcription runs as a separate `historia transcribe` process (`QProcess`);
  - callbacks for a destroyed window are dropped, and a login finishing after the
    window closed shuts its sidecar down.
- **Honest state display:**
  - the banner shows the engine's state;
  - "NOT RECORDING" stays visible until recording really starts;
  - Start is enabled only when the engine reports every present participant
    decided;
  - only `CAPTURED` (green) means saved and verified;
  - late joiners raise an alert;
  - the Health column shows the last save time and any undecryptable packets.
- **Closing the window** while recording asks, then finalizes before quitting.

## Consequences

- One more large dependency (~100 MB of Qt) but no web runtime.
- GUI flows are tested offscreen with pytest-qt against the fake sidecar
  (`tests/gui`), including a full record session, refusing to stop, closing while
  recording, the wizard's token check, the recovery prompt, and transcription from
  the Sessions tab.
- Phase 2's review shell can extend this window rather than replace it.
