# Historia architecture

## Architectural stance

Run Historia as a native Windows application. Keep the core portable, but avoid a
Windows-GUI-to-WSL-backend split during the MVP: it adds process lifecycle, path,
permissions, packaging, and diagnostics problems before capture is proven.

Use a ports-and-adapters layout. Core records know nothing about Discord, a
specific STT engine, a GUI toolkit, or an LLM provider. External systems implement
narrow interfaces and write through a single session repository.

Python 3.12 is a pragmatic starting point for fast capture/STT experiments. A
future PySide6 shell can stay native on Windows. These are suggested choices, not
irreversible commitments; the capture spike must validate actual Discord voice
receive support before dependency selection is frozen.

## System context

```mermaid
flowchart LR
    Operator[Operator / GM] -->|manual controls + consent states| UI[Windows control surface]
    Discord[Discord voice channel] -->|per-user voice packets| Capture[Capture adapter]
    UI --> Orchestrator[Session orchestrator]
    Orchestrator --> Capture
    Capture -->|incremental chunks| Vault[(Session evidence vault)]
    Vault --> STT[STT adapter]
    STT -->|raw responses + segments| Transcript[Transcript assembler]
    Transcript --> Vault
    Vault --> Review[Review and correction layer]
    Review --> Skills[Versioned skill pipeline]
    Skills --> History[(Campaign projections)]
    History --> UI

    classDef deferred stroke-dasharray: 5 5,opacity:0.7;
    class Skills,History deferred;
```

The dashed components are later phases. The review layer is Phase 2 (ADRs
0009–0011). The evidence vault is useful even if every
downstream service is unavailable.

## Capture-to-transcript sequence

```mermaid
sequenceDiagram
    actor O as Operator
    participant U as Windows control surface
    participant C as Consent/session service
    participant D as Discord capture adapter
    participant V as Evidence vault
    participant T as STT worker
    participant A as Transcript assembler

    O->>U: Select channel and create session
    U->>D: Connect without recording
    D-->>C: Roster + stable Discord IDs
    O->>C: Record consent/exclusion per participant
    C-->>U: Ready only when roster is resolved
    O->>U: Start recording
    U->>V: Create manifest (recording)
    U->>D: Start consenting participants
    loop While recording
        D->>V: Append per-speaker audio chunk + timing metadata
        V-->>D: Durable write acknowledged
        D->>V: Record join/leave/consent transitions
    end
    O->>U: Stop
    U->>D: Close active tracks
    D->>V: Flush chunks + checksums
    U->>V: Finalize manifest (captured)
    U->>T: Queue saved tracks
    loop Per track/chunk
        T->>V: Store immutable raw STT response
        T->>A: Normalized timestamped segments
    end
    A->>V: Write transcript JSONL + Markdown projection
```

Stopping capture completes the irreplaceable part. STT begins only from saved files
and may be restarted without reopening Discord.

## Capture sidecar boundary (ADR 0003)

Discord voice is handled by a Node process (`sidecar/src/main.mjs`), supervised by
`historia.capture.sidecar.SidecarProcess` and wrapped by
`historia.capture.discord.DiscordService`. They speak JSON lines over stdio:
commands on stdin, replies and events on stdout, redacted logs on stderr. The
protocol is documented at the top of `sidecar/src/protocol.mjs` and `main.mjs`.

- The bot token goes to the sidecar once, inside `hello` on stdin. It never
  appears in a command line, a log, or a manifest. Python stores it in Windows
  Credential Manager (`historia.secrets_store`).
- The sidecar forwards Opus only for users Python has subscribed (second consent
  gate). It never writes files.
- Arrival times are `process.hrtime` nanoseconds. A ping handshake measures the
  offset to Python's `perf_counter_ns` (both QPC), and the result is recorded in
  the manifest's `capture` block.
- The recording engine runs on its own thread (`recording/runner.py`). Sidecar
  events and operator actions are queued to it; the GUI and CLI never block it.
- If the sidecar exits unexpectedly the session finalizes `Interrupted`
  (`capture_crash`). If stdin closes because Python died, the sidecar leaves the
  channel and exits.

## Components and responsibilities

| Component | Owns | Must not own |
|---|---|---|
| Session orchestrator | State transitions, readiness gates, shutdown/finalize | Audio codecs, STT prompts, GUI widgets |
| Consent service | Per-session participant decisions and transitions | Legal conclusions or implicit consent |
| Discord capture adapter | Voice connection, stable user mapping, packet timing | Campaign interpretation |
| Evidence vault | Atomic writes, layout, checksums, manifests, immutable artifacts | Provider-specific logic |
| STT adapter | Audio-to-segment conversion and raw response capture | Destructive transcript edits |
| Transcript assembler | Time alignment, stable segment IDs, exports | Guessing canon or collapsing speakers |
| Correction layer | Append-only overlays linked to source spans | Rewriting raw evidence |
| Skill runner | Versioned inputs/outputs, provenance, retries | Provider-specific business logic |
| Projection builder | Rebuildable notes and timelines | Becoming the system of record |

## Session state machine

```mermaid
stateDiagram-v2
    [*] --> Draft
    Draft --> Connected: connect to Discord
    Connected --> Ready: roster consent resolved
    Ready --> Connected: new unresolved participant joins
    Connected --> Draft: disconnect before recording
    Ready --> Draft: disconnect before recording
    Ready --> Recording: manual start
    Recording --> Finalizing: manual stop / shutdown / disconnect
    Finalizing --> Captured: chunks and manifest durable
    Finalizing --> Interrupted: incomplete flush or integrity failure
    Captured --> Transcribing: enqueue STT
    Interrupted --> Transcribing: recover validated chunks
    Transcribing --> Transcribed: all selected tracks complete
    Transcribing --> TranscriptionFailed: retryable error
    TranscriptionFailed --> Transcribing: retry
    Transcribed --> [*]
```

Never label a session `Captured` merely because the UI received a stop click.
Finalize only after file handles close, metadata is written, and integrity checks
pass. An interrupted session is honest and recoverable.

Only an expected stop (operator stop or application shutdown) can end `Captured`.
An unexpected end (bot disconnect, capture-process crash, write fault) always ends
`Interrupted`, with `stop_reason` recorded, even when every completed chunk is
intact (vision.md acceptance scenario 5). The operator can start a new session that
records `continues_session_id`.

## Identity and clocks

Each session has a generated UUID. Each participant record uses the stable Discord
user ID plus a display-name snapshot. Track and chunk IDs are generated; filenames
are not identities.

Use two time domains:

- UTC ISO-8601 timestamps for correlation and display across systems.
- Monotonic offsets from session start for ordering, duration, and alignment.

Capture arrival time, any usable packet/sequence time, clock source, and conversion
assumptions. Audio segments should use half-open intervals `[start, end)` to avoid
boundary ambiguity. Reconnects open new participation and track intervals.

## Durable on-disk layout

Sessions live in a **Chronicle**: a user-chosen folder that holds one campaign's
evidence (ADR 0006). There is no global `data/` directory.

```text
<Chronicle folder>/
├── chronicle.json                   # id, name, created, schema_version
├── table/roles.jsonl                # who is GM, who plays whom: append-only snapshots
├── glossary/glossary.jsonl          # campaign glossary events (ADR 0010), mirrored in
│                                    # %APPDATA%\Historia\glossaries\<chronicle id>\
├── evaluation/runs.jsonl            # STT quality experiments, failures included
├── deletions.jsonl                  # what was deleted (counts, never content)
└── sessions/
    └── <session_uuid>/
        ├── manifest.json            # snapshot, atomically replaced
        ├── audit.jsonl              # append-only, source of truth
        ├── audio/
        │   └── <participant_uuid>/
        │       └── <track_uuid>/    # one per recording stretch (join x consent)
        │           ├── track.json
        │           ├── chunks.jsonl # append-only chunk index, source of truth
        │           ├── 000001.ogg   # Ogg Opus pass-through, 30 s (ADR 0004)
        │           └── 000002.ogg
        ├── stt/
        │   └── <run_uuid>/
        │       ├── run.json
        │       └── raw/<chunk_uuid>.json
        ├── transcript/              # projections; rebuildable
        │   ├── segments.jsonl       # schema v1: speaker, offsets, UTC, chunk spans
        │   ├── transcript.md        # the current STT run as heard, never edited
        │   ├── export.json
        │   ├── effective.md         # corrected transcript (Phase 2); rebuildable
        │   ├── effective.jsonl      # corrected lines, linked to audio, raw text, corrections
        │   ├── effective.json       # review base, revision, journal hash
        │   └── labels.jsonl, labels.json  # labels in effect, every line; rebuildable
        ├── corrections/             # Phase 2 review (ADR 0009)
        │   ├── base.json            # frozen review base: run, line rule, checksum
        │   ├── lines-<base>.jsonl   # the line projection frozen at the first correction
        │   ├── corrections.jsonl    # append-only correction events (the source of truth)
        │   ├── labels.jsonl         # append-only label events by people (ADR 0015)
        │   ├── audit-sample.json    # seeded random sample, written once
        │   └── .lock                # one reviewing window per session
        └── derived/
            └── classify-discourse/<run_uuid>/   # Phase 3 (ADR 0015)
                ├── run.json         # provenance, status, usage and cost
                ├── system.txt       # the exact system prompt
                └── windows/w001/    # input.json, attempt-N.json (raw), attempt-N.check.json,
                                     # result.json (validated labels)
```

Write a new chunk to a temporary sibling, flush it, atomically rename it, then add
its manifest/audit entry. Use bounded chunks so a crash cannot invalidate a
multi-hour file. Record byte length, duration, codec/container, sample format,
channel count, checksum, capture library version, and lifecycle status.

Prefer retaining the received/source codec when it is dependable and easily
validated; otherwise use a lossless, broadly playable archival representation.
Derived resamples for STT are disposable and reproducible.

## Core records

| Record | Essential fields |
|---|---|
| Session | ID, title, campaign ID, created/started/stopped UTC, monotonic origin, state, schema version |
| Participant | Internal ID, Discord user ID, display-name snapshot |
| Consent interval | Participant ID, state, effective offset, recorded by, evidence/note |
| Participation interval | Participant ID, joined/left offsets, connection instance |
| Audio track/chunk | IDs, participant/interval IDs, offsets, format, path, checksum, status |
| STT run | ID, provider/model, settings, input chunk IDs/checksums, status, raw response paths |
| Transcript segment | ID, speaker ID, text, offsets, confidence, language, source chunk/span |
| Correction | ID, target/source span, before/after, type, reason, author, time, supersedes |
| Skill run | Definition/schema version, provider/model/settings, input IDs, output IDs, usage/cost, status |
| Evaluation run | Skill/run IDs, blinded labels/order, rubric, judge, scores, preference, rationale |

SQLite can later index these records and support transactions, but the evidence
files and self-describing manifests should remain portable and inspectable. Treat
the database as an index/projection until recovery and migration behavior is proven.

## Review overlay (Phase 2)

- `review.session.ReviewSession` is the only writer of `corrections/`. It
  validates every event against the state in effect before appending it.
- Effective transcript = fold(frozen base lines, events). Any revision can be
  rebuilt.
- Speaker corrections change the attributed participant, never the source
  track.
- The glossary (`review.glossary`) is Chronicle-wide and merged by union with
  its per-user mirror on every open.
- Suggestions (`review.suggestions`) are computed, never stored as content.
  Accepting one writes a normal correction whose `origin` names its generator.
- Playback (`playback/`) decodes spans straight from the chunks behind an
  `AudioOutput` port (sounddevice). It is never on the recording path.
- Export and deletion (`review.manage`) always plan first and re-check the plan
  before running. Deleting one participant's data is the one sanctioned rewrite
  of raw output (design study §9).

## Discourse classification (Phase 3)

- `skills.provider` is the only way to a language model. Classification uses
  `local_provider` (a loopback OpenAI-compatible server), usually llama-server started
  for the run by `llama_server` (ADR 0016). `anthropic_provider` serves evaluation only.
- `skills.classify` holds one concrete skill: `windows` (partition), `prompt`,
  `validate`, `run` (engine), `labels` (overlay and projection), `attention`.
  The shared skill contract is extracted in Phase 4 from two skills.
- Only `skills.classify.run` writes under `derived/`; only `LabelReview` writes
  `corrections/labels.jsonl`, under the review lock.
- A provider that sends text off the computer gets only the lines of people with a
  `model_text_consent` record in `audit.jsonl`; local models get every line.
- Effective label = a person's value, else the newest completed run's. Failed,
  incomplete and pilot runs do not take effect by themselves.

## Data lineage and correction model

```mermaid
flowchart TD
    A[Audio chunk] -->|time span| T[Transcript segment]
    T --> S[Source span]
    S --> C[Extracted claim]
    C --> K[Canon assessment]
    C --> E[Event / character observation]
    K --> N[Session and campaign notes]
    E --> N
    R[User correction] -.supersedes / annotates.-> T
    R -.rebuilds.-> C
    R -.rebuilds.-> K
    R -.rebuilds.-> E
    R -.rebuilds.-> N
```

Derived records store the exact input IDs and versioned definition that created
them. A correction invalidates or supersedes affected projections; it does not
edit audio, delete the original segment, or erase an earlier model run.

## STT design

Transcribe per participant track so attribution is inherited, not diarized. Submit
bounded chunks with overlap or contextual hints if the backend needs them. Convert
provider timestamps to session monotonic offsets, deduplicate overlap, and merge all
speakers by start time while retaining simultaneous segments.

Keep provider-independent request/result models. Persist the raw response before
normalization. Store model/version, language, prompt vocabulary if used, decoding
settings, timestamps, confidence/log-probability where available, and error details.

Fantasy names should be corrected through the overlay. A later campaign glossary
may improve retries, but it must not silently rewrite the source transcript.

## Failure handling

- **Discord disconnect:** close/flush current intervals, mark interruption, retry
  connection only under explicit policy, and never overwrite prior chunks.
- **Participant reconnect:** create a new connection and track interval tied to the
  same stable participant identity.
- **Disk full/write error:** surface a prominent recording fault, stop claiming that
  capture is healthy, preserve completed chunks, and finalize as interrupted.
- **Application termination:** handle normal shutdown; on restart, scan nonterminal
  manifests, validate finalized chunks, and offer recovery
  (`recording/recovery.py`, `historia recover`).
  - Indexed chunks are verified.
  - Committed but unindexed chunks are adopted.
  - Each `.partial` is salvaged up to its last complete Ogg page into its final
    name; the partial is kept.
  - The session ends `interrupted` with `stop_reason = app_crash`.
  - A live recorder holds `<session>/.lock` (an OS file lock), so recovery never
    touches a session that is still recording. Recovery waits up to 3 s for a dead
    process's lock, because Windows releases it asynchronously.
- **STT/provider failure:** retain queued inputs and run metadata; retry idempotently
  into a new attempt without touching audio.
- **Partial derived run:** mark failed, keep diagnostics, and exclude it from current
  projections unless explicitly inspected.

The UI must distinguish `connected`, `recording`, `writing`, `interrupted`, and
`captured`; a green Discord connection icon is not evidence that files are safe.

## Security and privacy

- Store API/bot secrets in environment variables or the Windows credential store.
- Default data to a user-selected local directory with restrictive permissions.
- Provide explicit retention/export/delete workflows in a later phase; deletions
  should enumerate exact affected source and derived artifacts before execution.
- Avoid cloud upload unless the chosen STT/model provider requires it and the user
  knowingly selects that provider.
- Treat transcripts as sensitive. Do not include real session content in fixtures,
  diagnostics, analytics, or bug reports by default.

## Package shape

```text
src/historia/
├── app.py               # composition root only
├── core/                # provider-independent records and state rules
├── capture/             # capture port, timeline, Ogg Opus chunker; Discord adapter(s)
├── recording/           # session orchestrator: consent gates, tracks, finalization
├── storage/             # Chronicles, evidence vault, atomic file operations
├── transcription/       # STT ports/adapters and transcript assembly
├── review/              # Phase 2: review base, corrections, glossary, suggestions, flags, export/delete
├── playback/            # Phase 2: span decoding and audio output port
├── skills/              # Phase 3: provider port, text consent, table roster, classify/
└── evaluation/          # STT metrics and harness; discourse fixtures; later: blinded evaluation
```

The seed includes boundaries but intentionally no speculative implementation.
