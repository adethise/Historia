# Phase 1 gate test (two people)

This is the Phase 1 human checkpoint. It demonstrates the six exit gates in
`CLAUDE.md` and the six MVP acceptance scenarios in `docs/vision.md` with real
people on real Discord clients.

Total time is about 25 minutes. Run it before the first real session.

> **Status (2026-11-22):** the Phase 1 checkpoint was closed without this test.
> The first real session (5 people, 4½ hours) was accepted as sufficient
> evidence; see `docs/plans/phase-1.md`, "Checkpoint outcome". Keep this script
> to re-check the cases a real session doesn't exercise (exclusion, a pending
> late joiner, withdrawal, bot disconnect), for example after a Discord or
> `@discordjs/voice` update.

## People and setup

- **A, the operator:** runs Historia on the Windows PC (Discord desktop app).
- **B, the participant:** any Discord client on another device.
- **C (optional):** a third account or person, used for the "excluded" and
  "late joiner" checks. Without C, those two checks use the bot-exclusion
  evidence from the automated tests instead; note that in the checklist.

Before starting:

1. Historia is installed (`docs/operator-guide.md` §1), Discord setup is done (§2),
   and the bot has been invited to the server.
2. Everyone has agreed to be recorded for this test. The recordings are
   test-only and are deleted afterwards (step 9).
3. A and B are in the same voice channel, wearing headphones (no speaker bleed),
   with Discord's noise suppression **off** for the clap test (User Settings →
   Voice & Video → Noise Suppression: None).

Print or keep this page open. Times marked **T+** are from the moment the
recording timer starts.

## Part 1: Consent, capture, overlap, alignment, reconnect (session "Gate 1")

| Step | Who | Action | Expected |
|---|---|---|---|
| 1 | A | Create Chronicle **Gate test** in an empty folder. Record tab: pick server and channel, name **Gate 1**, **Join channel**. (C stays out of the channel for now.) | Orange banner **CONNECTED — NOT RECORDING**. A and B listed as *pending*. **Start recording** disabled. |
| 2 | A | Press **Consents** for A only. | Start still disabled (B undecided). **Gate: no start before consent.** |
| 3 | A | Press **Consents** for B. | Blue **READY**. Start enabled. |
| 4 | A | **Start recording.** | Red **● RECORDING** with a running timer. A and B show "● recording". |
| 5 | A, then B | T+0:10 A says: *"Line one. The dragon sleeps beneath the mountain."* Then B says: *"Line two. We should sneak past it at midnight."* | Health shows "saved … s ago" for both within 30 s. |
| 6 | A and B together | T+0:30 Both count aloud **one to ten together**, at the same pace, over each other. | (overlap) |
| 7 | A and B | T+0:50 A says *"Three, two, one,"* and on the next beat **both clap once**, sharply, near the mic. Wait 5 s; repeat. Wait 5 s; repeat (3 claps). | (alignment) |
| 8 | C, then A | If present: C **joins the channel now** (a late joiner). A presses **Exclude** for C. C then talks for ~10 s. | On joining: orange alert "C joined and is NOT recorded"; C is *pending* and "no" under Recording. After Exclude: C stays "no". Nothing of C is received or stored (the bot never subscribes to C). |
| 9 | B | T+1:20 B **disconnects** from the voice channel, waits ~10 s, **rejoins**. | B shows "left", then "yes" again, and is recorded again automatically ("● recording"). |
| 10 | B | B says: *"Line three. I'm back after reconnecting."* | |
| 11 | C | If present: C leaves and rejoins. | C stays *excluded* and unrecorded: a decision holds for the whole session. |
| 12 | A | T+~2:00 **Stop recording**, confirm. | Green **CAPTURED — every track is saved and verified**. **Gate 6.** |

## Part 2: Evidence for Part 1

In a terminal in the Historia folder (replace the path):

```powershell
uv run historia verify --chronicle "D:\Gate test" --json gate1-evidence.json
```

Expected in the report:

- `RESULT: PASS`, with every check `[PASS]`.
- A: 1 interval, 1 track. B: **2 intervals, 2 tracks** (reconnect). C: **0 tracks**,
  no PROBLEM line.
- **Overlapping speech:** `A + B` around **3–8 s** (the counting, plus claps).
- **Speech starts at:** find the three clap onsets in A's list and in B's list.
  They are three short bursts about 5 s apart, between T+0:50 and T+1:10; B's
  list has nothing in between, while A's also contains each "three, two, one".
  Each A/B clap pair should differ by **≤ 0.25 s**. Human clapping in different rooms is itself only accurate to about
  0.1 s; the automated bot test measured ≤ 25 ms between tracks.

Then listen: open the session folder from the **Sessions** tab, and play one A
chunk and one B chunk in VLC. During the counting you should hear only that
person's voice, clearly, in each file (separate tracks, overlap preserved).

## Part 3: Kill transcription, then retry (Gate 5)

1. In a terminal, start a deliberately slow CPU transcription:
   ```powershell
   uv run historia transcribe --chronicle "D:\Gate test" --model large-v3 --device cpu
   ```
2. As soon as it prints `Transcribing …`, **close the terminal window** (a hard
   kill).
3. Open a new terminal and run `uv run historia verify --chronicle "D:\Gate test"`.
   Expected: `RESULT: PASS` (every checksum still matches). The state shows
   **transcribing** (honest: the worker died mid-run).
4. Retry from the window: **Sessions** tab → select **Gate 1** → **Transcribe
   selected** (model `auto`).
   Expected: state **transcribed**. `verify` lists two runs: `abandoned` and
   `completed`.
5. **Open transcript.** Expected:
   - lines 1, 2, and 3 attributed to A, B, and B, in that order;
   - the counting appears for both speakers, marked ⇄;
   - the header says Speakers recorded: A, B, and Not recorded: C (excluded) if C
     took part.

## Part 4: Unexpected endings (scenario 5)

**4a. Bot disconnected:**

1. Record tab: name **Gate 2**, **Join channel**, consent A and B, **Start**.
2. Talk for ~40 s. Then, in Discord, right-click the Historia bot in the channel →
   **Disconnect**.
3. Expected: dark red **INTERRUPTED** banner, reason *bot disconnect*.
4. `uv run historia verify --chronicle "D:\Gate test"` (latest session) → every
   check PASS, state `interrupted`, stop reason `bot_disconnect`.

**4b. Application crash:**

1. Name **Gate 3**, join, consent, **Start**, talk for ~45 s.
2. Open Task Manager and **End task** on Historia (the *Python* process
   `pythonw.exe`, or the terminal running it).
3. Reopen Historia and open **Gate test**. Expected: a prompt about unfinished
   sessions → **Yes** → a recovery summary: `recording → interrupted`, chunks
   verified, one salvaged.
4. `verify` on Gate 3 → PASS, stop reason `app_crash`.

## Checklist

Tick each box and keep `gate1-evidence.json`.

| # | Exit gate / scenario | Evidence | ✓ |
|---|---|---|---|
| G1 | Both speakers produce separate, playable files | verify: per-person tracks, "playable" PASS; VLC playback | ☐ |
| G2 | Overlapping speech preserved on both tracks | verify: A + B overlap seconds; counting audible alone in each file | ☐ |
| G3 | Timestamps align closely enough to merge | clap onsets differ ≤ 0.25 s; transcript order correct | ☐ |
| G4 | Late join and reconnect create traceable intervals, nothing overwritten | B: 2 intervals / 2 tracks; C late-join alert (step 8); "no chunk file shared or overwritten" PASS | ☐ |
| G5 | Killing STT leaves audio intact and retryable | Part 3: verify PASS after kill; abandoned + completed runs | ☐ |
| G6 | Stopping produces a complete manifest and explicit terminal state | CAPTURED banner; verify "explicit terminal capture state" + "every track closed with an end time" PASS | ☐ |
| S1 | Cannot start until everyone decided; excluded produce no audio | step 2; C 0 tracks (or automated bot evidence) | ☐ |
| S2 | Simultaneous speech intelligible on both recordings | G2 listening check | ☐ |
| S3 | Disconnect/return → traceable intervals, first recording intact | G4 | ☐ |
| S4 | STT crash → intact audio, retry possible | G5 | ☐ |
| S5 | App or Discord failure → completed chunks playable, manifest says interrupted | Part 4a and 4b | ☐ |
| S6 | Transcript gives speaker, start/end, source track and chunk per segment | `transcript\segments.jsonl`: `speaker`, `start_utc`/`end_utc`, `source.track_id`, `source.chunks` | ☐ |

## Afterwards

- Report the result. If anything failed, keep the Chronicle folder: it is the
  evidence needed to fix it.
- If everything passed, delete the **Gate test** Chronicle folder (it holds real
  voices) and schedule the first real session.
