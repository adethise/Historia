# 0004 — Archival format, chunk length, shared timeline, and clocks

- Status: Accepted; resync rule amended by 0003 after the capture spike (RTP does
  not advance across pauses: placement now switches to arrival time when a packet
  is more than 100 ms later than RTP predicts)
- Date: 2026-11-20

## Context

Discord delivers each speaker as 20 ms Opus packets (48 kHz, stereo) with RTP
sequence numbers and timestamps, and sends nothing while a speaker is silent. Tracks
must stay aligned on one session timeline so transcripts merge correctly, a crash
must lose only a bounded amount, and every chunk must play on its own.

## Decision

**Format: Ogg Opus, passed through.** Received packets are stored without
re-encoding (no generational loss, ~8 KB/s per speaker). Each chunk is an
independent Ogg Opus file with its own serial number, header pages, and granule
positions from zero. Historia includes a small muxer (`capture/ogg.py`). Pre-skip is 0,
so decoded sample *N* of a chunk is at `chunk.start_sample + N` on the session
timeline.

**Chunks: 30 s of timeline**, i.e. 1500 frames. Pages are written and fsynced every
50 packets (~1 s) to `NNNNNN.ogg.partial`. A complete chunk is fsynced and renamed
exclusively to `NNNNNN.ogg`, and only then indexed in `chunks.jsonl` with its
checksum. Worst case on crash: ~1 s of unflushed audio. The open chunk's partial file
can be salvaged up to its last complete page.

**Timeline.** Positions are absolute 48 kHz sample indices from the session origin.
- Within a burst (same SSRC, RTP step ≤ 5 s), a packet is placed by its RTP delta
  from the previous packet.
- A new burst, a new SSRC, or an RTP placement more than 1 s away from arrival time
  is placed by arrival time.
- Gaps are filled with 20 ms Opus silence frames (`F8 FF FE`), rounded to the nearest
  frame (alignment error ≤ 10 ms).
- Silent tracks are advanced to `now − 1 s` (jitter lag) each tick so chunks keep
  rolling. The 1 s lag leaves room for late packets.
- Real speech is never dropped for timing: a packet whose slot is already written is
  appended at the current position and the shift is counted. Only exact duplicates
  and packets ≤ 100 sequence numbers older than the last one are dropped (counted). A
  larger backward jump is treated as a sender restart.

**Clocks.**
- Monotonic time is `time.perf_counter_ns()` (QueryPerformanceCounter on Windows).
  `time.monotonic_ns()` on Python 3.12/Windows has ~15 ms resolution.
- The session origin is the moment the session is created. The manifest records the
  offset at which recording started.
- The capture sidecar will stamp arrival with Node's `process.hrtime`, also QPC. A
  ping/pong handshake measures the offset and round-trip time, and both are recorded
  in the manifest (increment 7).

## Consequences

- Chunks open in any Opus-capable player (verified in tests by decoding with
  ffmpeg/PyAV and checking burst positions within 20 ms across chunk boundaries).
- STT needs a decode step. That's cheap and reproducible: derived audio is
  disposable.
- If the spike shows that Discord's RTP timestamps don't advance during silence, or
  that reordering is common, the constants (burst step, resync, reorder window,
  jitter lag) change here. The structure doesn't.
- A packet shift is visible in each track's `stats`, so timing degradation is
  measurable rather than silent.
