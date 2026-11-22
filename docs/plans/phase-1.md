# Phase 1 plan — capture and transcription (with Chronicles and a GUI)

## Context

The repo has design docs, ADR 0001, and an empty Python 3.12 skeleton. Phase 1
(`docs/roadmap.md`) gets us to the first real session: consent-gated
per-participant Discord recording, a durable evidence vault, post-capture STT,
and JSONL/Markdown transcripts.

The user widened the operator surface:
- **A PySide6 GUI**, not a CLI.
- **Chronicles.** A Chronicle is a user-chosen folder that holds one campaign's
  sessions, audio and transcripts. The term replaces "workspace". Basic campaign
  grouping moves from Phase 2 into Phase 1.
- **Easy Discord connection.** A guided bot-setup wizard, then server and
  voice-channel dropdowns that fill in live.
- **Local Whisper** (faster-whisper) for STT, so no voice audio leaves the PC.

The rule from CLAUDE.md still applies: the GUI stays functional, not polished,
and must never be what keeps source audio alive.

### Facts that shape the plan (checked 2026-11-20)
- Since 2026-03-02 Discord only accepts voice connections that use DAVE
  end-to-end encryption. A bot without DAVE is rejected with close code 4017.
- `@discordjs/voice` 0.19.2 with `@snazzah/davey` can receive DAVE audio as
  per-user Opus streams. One open bug (discord.js #11653) breaks decryption when
  the bot joins a channel where people are already talking, which is exactly how
  a TTRPG session starts.
- In Python, receive only works through community forks of
  `discord-ext-voice-recv` plus discord.py forks. The upstream extension has no
  DAVE support.
- A bot can only list servers it has been invited to. Each operator therefore
  creates their own bot application once (a bot token can't be shipped inside
  the app). The wizard makes that step painless. After that, the server list,
  channel list and live roster all come from the bot.

## Architecture decisions (each becomes an ADR)

1. **Capture runs as a thin Node sidecar** (expected; the spike in increment 2
   confirms it). `sidecar/` is a native Windows Node LTS (24) process using
   discord.js 14 + `@discordjs/voice` + davey, all at pinned versions. It only
   relays:
   - guild, channel and voice-state events;
   - per-user Opus packets (user ID, SSRC, sequence number, RTP timestamp,
     high-resolution arrival time);
   - decryption errors.

   It talks JSON lines over stdio: commands on stdin, events on stdout, logs on
   stderr. The token arrives on stdin, never on the command line. If stdin hits
   EOF (the parent died), the sidecar exits. **Python has no Discord
   dependency.** This keeps all evidence writing in one tested language. If the
   spike shows a Python library is dependable instead, only the adapter
   changes.
2. **Recording engine.** Orchestrator, consent, timeline and vault are pure
   Python with no Qt imports. They run on their own thread with an asyncio loop.
   The GUI only watches through a thread-safe event bus. A headless
   `historia record` CLI drives the same engine, which proves that recording
   doesn't depend on the GUI.
3. **Archival format.**
   - Ogg Opus, passed through exactly as received (no re-encoding).
   - Gaps where Discord sent nothing are filled with Opus silence frames, so
     every chunk covers a continuous timeline.
   - Chunks are fixed 30 s windows of that timeline, so a crash loses at most
     30 s.
   - A burst of speech is placed by its arrival time; packets within the burst
     follow RTP timestamp deltas.
   - Python stamps time with `perf_counter_ns` (QPC). A ping/pong handshake
     measures the clock offset and round-trip time between the sidecar and
     Python, and the result is stored in the manifest.
4. **Chronicle layout** (replaces `data/sessions/` in `architecture.md`):
   ```
   <Chronicle folder>/chronicle.json        # id, name, created, schema_version
   <Chronicle folder>/sessions/<session_uuid>/
       manifest.json  audit.jsonl
       audio/<participant_uuid>/<interval_id>/track.json, chunks.jsonl, 000001.ogg …
       stt/<run_uuid>/run.json, raw/<input_id>.json
       transcript/segments.jsonl, transcript.md
   ```
   - The append-only journals (`audit.jsonl`, `chunks.jsonl`) are the source of
     truth.
   - `manifest.json` is a snapshot, rewritten atomically and rebuilt at
     finalize and during recovery.
   - Chunks are written to a temp file, fsynced, then renamed with an exclusive
     create, so nothing is ever overwritten. Only after that is the chunk
     recorded with its checksum.
   - App settings (recent Chronicles, last server and channel) live in
     `%APPDATA%\Historia\settings.json`.
   - The bot token is stored in Windows Credential Manager via `keyring`.
5. **STT.**
   - faster-whisper runs in a separate `historia stt-worker` subprocess, so it
     can be killed safely (gate test 5).
   - It works per participant interval. Chunks are decoded through PyAV into a
     disposable 16 kHz cache with the VAD filter on.
   - The raw response is saved before anything is normalized.
   - Each retry is a new run UUID.
   - Model and device are configurable; the default is chosen from GPU
     availability.
6. **Bot disconnect handling.** If the bot disconnects mid-session, the session
   finalizes as Interrupted with `stop_reason=bot_disconnect` (amended during
   increment 6 to match vision.md acceptance scenario 5: any unexpected end is
   Interrupted, even when every chunk is intact). The operator can then start a linked new
   session (`continues_session_id`). The state machine in `architecture.md`
   stays unchanged.

## Increments

Each increment names the audio-loss or misattribution failure it guards against,
and its test.

1. **Tooling (ADR 0002).**
   - Python: uv, pytest (+ pytest-qt), ruff.
   - Node: node:test.
   - A test that scans the repo for Discord-token patterns.
   - `scripts/install.ps1`.
   - *Guards:* a leaked token.
2. **Capture spike (ADR 0003, decides the stack).**
   - Time-boxed comparison of the Node sidecar against the Python fork. The test
     uses one recorder bot plus two "emitter" bots that play known synthetic
     audio, with overlap, into a private test server.
   - Measure: separate streams per user, overlap kept on both, decryption when
     the bot joins a channel with people already in it (#11653), packet timing
     and jitter, behavior on reconnect.
   - The same harness later becomes the automated live end-to-end suite
     (`pytest -m live`, opt-in, tokens taken from env vars).
   - **Needs the user once:** a test server and three bot applications.
   - *Guards:* picking a library that silently drops audio.
3. **Core records and state machine** (`core/`).
   - Session, Participant, ConsentInterval, ParticipationInterval, Track, Chunk,
     SttRun, TranscriptSegment; transition rules and readiness gates.
   - *Guards:* recording before consent; a false Captured state.
   - *Test:* transition table, plus property tests for illegal transitions.
4. **Chronicle and evidence vault** (`storage/`).
   - Creating and opening a Chronicle, the session directory, atomic writes,
     journals, checksums, the manifest snapshot, the never-overwrite rule.
   - *Guards:* a torn write; an overwrite.
   - *Tests:* fault-injecting file shim (disk full, crash between rename and
     journal append); a test that a second write to the same chunk path fails.
5. **Timeline and Ogg Opus chunker** (`capture/`).
   - Silence fill, 30 s rollover, duplicate or out-of-order packets, RTP wrap,
     long silence.
   - *Guards:* drift and misalignment.
   - *Tests:* synthetic packets → decode with PyAV → assert the duration equals
     the timeline length and that bursts land at the expected offsets (±20 ms).
6. **Recording engine against a fake capture source.**
   - Consent gate: nothing is subscribed or written for anyone not consented.
     Packets from anyone without affirmative consent are dropped and audited.
   - A late joiner shows as Pending and is not recorded.
   - Withdrawal closes the track immediately.
   - Leave and rejoin creates a new interval.
   - Finalize on stop, bot disconnect, shutdown, and write fault.
   - The `historia record` CLI moved to increment 7, where a real capture source
     exists to drive it.
   - *Guards:* recording without consent; misattribution; losing a session on
     any of these stop paths.
   - *Test:* scripted fake-sidecar scenarios that mirror MVP acceptance
     scenarios 1, 3 and 5.
7. **Real sidecar adapter.**
   - The JSON-lines protocol and a Python supervisor that spawns the sidecar,
     passes the token on stdin, detects a sidecar crash and finalizes as
     Interrupted, and runs the clock sync.
   - The sidecar subscribes only to users Python has allowlisted (a second
     consent gate).
   - Decryption errors appear as a per-participant health warning.
   - *Tests:* Node unit tests; a Python contract test against a fake sidecar;
     a live test with the emitter bots.
8. **Recovery on startup.**
   - Scan sessions in non-terminal states, check committed chunks, and salvage
     temp chunks up to the last complete Ogg page into a recovered, flagged
     chunk (never delete them). Mark the session Interrupted.
   - *Test:* kill the engine mid-chunk → restart → check the outcome.
9. **STT** (`transcription/`).
   - The port, the faster-whisper adapter, the worker subprocess, raw output
     saved first, retries.
   - *Guards:* STT damaging or blocking audio.
   - *Tests:* a fake STT; killing the worker mid-run leaves audio checksums
     unchanged and the run retryable; a slow-marked test with a tiny model on a
     synthetic speech fixture.
10. **Transcript assembly and export.**
    - Map STT timestamps to session offsets through the chunk table, merge all
      speakers by start time, keep overlaps (flagged), and give segments stable
      IDs.
    - Each segment carries speaker ID, display-name snapshot, start/end offset
      and UTC time, source track, chunk(s) and span.
    - Writes `segments.jsonl` and `transcript.md`.
    - *Test:* golden files covering two overlapping speakers and a segment that
      spans two chunks (acceptance scenario 6).
11. **GUI** (`gui/`, PySide6, thin views over the engine). Screens:
    - (a) Chronicle picker: new, open, recent.
    - (b) Discord setup wizard: a link to the Developer Portal → paste the token
      → validate it → show the bot's name → a one-click invite link (scope
      `bot`, permissions View Channel + Connect) → wait until the server
      appears.
    - (c) Session screen:
      - server and voice-channel dropdowns, filled live;
      - a required session name;
      - a Connect button that does not start recording;
      - the live roster with Consent, Exclude or Pending per participant;
      - Start, which stays disabled until the roster is resolved, and Stop;
      - a large banner showing Connected, Recording, Writing, Interrupted or
        Captured;
      - per-track health: age of the last written chunk, decryption errors.
    - (d) Session list: state, Transcribe / Retry, open the folder.
    - (e) Recovery prompt.
    - Closing the window while recording asks for confirmation, then finalizes.
    - *Tests:* pytest-qt on the view-models (Start gating, banner states).
12. **Install, logs, operator guide, gate script.**
    - A log redaction test (no token, no transcript text).
    - `docs/operator-guide.md`.
    - `docs/gate-test.md`: a scripted two-person test covering all six exit
      gates, plus a checklist for collecting evidence.
13. **Human checkpoint.** The user runs the gate test with a second person, then
    records a real session.

## Doc updates (as part of the increments)
- `docs/plans/phase-1.md`: this plan, written first.
- ADRs 0002 (tooling), 0003 (capture stack), 0004 (archival format, chunk
  length, timeline/silence and clocks), 0005 (local Whisper STT), and 0006
  (PySide6 operator surface, Chronicle layout, token storage). Add all of them
  to the ADR index.
- `docs/architecture.md`: on-disk layout and sidecar boundary.
- `docs/roadmap.md`: the Phase 1 scope gains the GUI and Chronicles; Phase 2
  keeps the review shell.
- `CLAUDE.md`: project state.

## Verification
- `uv run pytest` (unit, contract and fault-injection tests) and
  `npm test --prefix sidecar` both pass and are reported with exact counts.
- `uv run pytest -m live` with the emitter bots shows separate tracks, overlap
  kept, reconnect intervals, and the bot joining a channel with people already
  in it.
- Manual: launch with `uv run historia` → create a Chronicle → wizard → pick the
  server and channel → consent → record → stop → transcribe → open
  `transcript.md`.
- The final gate (needs the user): `docs/gate-test.md` with two people.

## Checkpoint outcome (2026-11-22): closed

The user closed the Phase 1 checkpoint and judged the first real session
sufficient instead of the scripted two-person gate test. That session was
recorded 2026-11-21 (Chronicle *Kingmaker*): 4 h 37 min, 5 people on real
Discord desktop clients, all consenting. It was transcribed in 59 min and
merged into `main` at 6dc4a58. `historia verify` on it passes every check.

| Exit gate (`CLAUDE.md`) | Evidence |
|---|---|
| Separate, playable files | 5 participants, each with their own tracks (9 tracks, 2,750 chunks), every chunk playable and matching its checksum. |
| Overlapping speech on both tracks | 862 s of overlapping speech across the 10 speaker pairs, kept on each track. |
| Timestamps align for merging | The 5 tracks merged into one time-ordered transcript that reads as coherent dialogue (with lines split at pauses, ADR 0008). Not measured with the scripted clap test. |
| Late join / reconnect traceable, nothing overwritten | 3 participants dropped and rejoined (3, 2, and 2 intervals); each rejoin opened a new track, and no chunk file was shared or overwritten. |
| Killing STT leaves audio intact and retryable | Not exercised in the real session; covered by `tests/transcription/test_kill_worker.py`, which kills a real worker process. After the real run, every chunk still matches its checksum. |
| Stop gives a complete manifest and terminal state | Stopped by the operator → Captured → Transcribed; every track closed with an end time. |

Not shown with real people, and covered only by automated or bot-driven tests:
- excluding a person who is present;
- a late joiner whose consent is still pending;
- withdrawal of consent;
- the bot being disconnected (Interrupted);
- crash recovery.

`docs/gate-test.md` stays available to re-check these by hand, for example after
a Discord or `@discordjs/voice` update.

Open items carried forward:
- about 1 s of undecryptable packets on tracks opened after a rejoin (cause
  unknown);
- the discord.js #11653 workaround is validated by unit tests only.
