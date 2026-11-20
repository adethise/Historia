# 0003 — Capture stack: Node sidecar with @discordjs/voice and a receive tap

- Status: Accepted
- Date: 2026-11-20
- Amends: 0004 (timeline resync rule)

## Context

Since 2026-03-02 Discord only accepts DAVE (end-to-end encrypted) voice connections.
Python receive needs community forks of both discord.py and
`discord-ext-voice-recv`. `@discordjs/voice` 0.19.2 is the maintained official
release, with DAVE through `@snazzah/davey`. A known bug (discord.js #11653) can
destroy a speaker's receive stream after an MLS welcome at transition 0.

Spike (increment 2, `sidecar/spike/spike.mjs`, `scripts/spike_analyze.py`):
- One recorder bot and two emitter bots in a private-use voice channel, on Windows
  11, Node 24.21, discord.js 14.28.1, `@discordjs/voice` 0.19.2, davey 0.1.12.
- The emitters played known synthetic Opus tones: overlapping speech, a 2.9 s
  pause, a 0.6 s pause, and emitter B leaving and rejoining.
- Received packets were replayed through Historia's own timeline and Ogg chunker,
  decoded with ffmpeg, and compared against each emitter's play-start time (same
  QPC clock).
- Three live runs. Two after the fixes below: emitters joining first and recorder
  joining first.

| Measure (final two runs) | Result |
|---|---|
| Per-user streams | separate, attributed by user ID; B's rejoin gets a new SSRC |
| DAVE decryption failures | 0 |
| Packet loss / duplicates / reordering | 0 / 0 / 0 |
| Bursts recovered | 5 of 5 per run, full length |
| Overlap (~0.9 s window) | both tracks at full level |
| Play-to-capture latency | 64–89 ms; ≤ 25 ms spread between speakers |
| Inter-arrival jitter vs RTP | p95 ≈ 14 ms, max 32 ms |
| RTP across a pause | advances one frame only (2.9 s pause → 20 ms RTP step) |

The first run exposed three problems, fixed before the final runs:
1. The first packet of each burst arrives about 4 ms before Discord maps its SSRC
   to a user. DAVE can't decrypt without the user ID, so the packet was lost.
2. Senders do not advance RTP across silence, so trusting RTP within 1 s of
   arrival time would collapse pauses shorter than 1 s.
3. The spike's debug filter let raw voice-gateway payloads, including the
   per-connection secret key, into the local spike log. It was scrubbed, and the
   filter now drops all `[WS]` lines and anything mentioning token, secret or key.

The Python fork route was not run. The Node route met every criterion, so the time
box went to a second join order instead. The forks would also add two unmaintained
dependencies on the evidence path.

## Decision

- **Capture runs in a Node sidecar** (`sidecar/`) as a native Windows process
  (Node ≥ 22 LTS; 24 used here). Dependencies are pinned exactly in
  `package.json`/`package-lock.json`: discord.js 14.28.1 and `@discordjs/voice`
  0.19.2, with davey 0.1.12 via the lockfile.
- **Receive goes through a tap** (`sidecar/src/receive.mjs`) that replaces
  `VoiceReceiver.onUdpMessage` and calls the library's own transport and DAVE
  decryption. The tap:
  - keeps RTP SSRC, sequence number and timestamp, plus a `process.hrtime`
    arrival time;
  - only considers RTP Opus packets;
  - never decrypts users outside the allowlist (the second consent gate);
  - reports decryption errors without destroying anything;
  - recovers from a failed transition at ID 0 itself (#11653);
  - holds packets for an unmapped SSRC for up to 1 s and replays them once the
    sender is known.
- Python keeps the evidence path. The sidecar only relays (increment 7 defines the
  JSON-lines protocol).
- **Timeline rule change (amends 0004):** within a burst a packet is placed by RTP
  only if it arrives no more than **100 ms later** than RTP predicts (or no more
  than 1 s earlier). A later arrival means a pause and is placed by arrival time.
  Overlaps up to half a frame are silence rounding, not shifts.

## Consequences

- The tap depends on internal fields of `@discordjs/voice` 0.19.2 (`onUdpMessage`,
  `parsePacket`, `ssrcMap`, `speaking`, the DAVE session's `lastTransitionId`,
  `reinitializing` and `recoverFromInvalidTransition`). It is pinned exactly and
  unit-tested (`npm test --prefix sidecar`). Any upgrade means rerunning the spike:
  `scripts/spike_analyze.py tones`, `node sidecar/spike/spike.mjs`, then
  `analyze`.
- The #11653 transition-0 path is covered by a unit test only. Live runs saw a
  commit at transition 0 (recorder first), but a later transition arrived before
  any decryption failure.
- The emitters were bots using `@discordjs/voice`. Desktop and mobile Discord
  clients may differ in pacing, DTX, or RTP behavior. The two-person gate test
  validates real clients, and the timeline's stats (`pause_resyncs`,
  `shifted_packets`, decryption failures) make any difference visible.
- Installs now need Node and `npm ci` in `sidecar/` (added to
  `scripts/install.ps1`).
