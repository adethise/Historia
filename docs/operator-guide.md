# Historia operator guide

Historia records a Discord voice session, with every recorded person's consent, as
one separate audio track per person. Afterwards it transcribes those tracks on
your own computer into a timestamped, speaker-attributed transcript.

It does not record anyone automatically. It does not record anyone who hasn't
consented, and it never uploads audio. The operator remains responsible for the
group's agreement about recording, storage, and deletion, and for Discord's rules
and local law.

---

## 1. Install (once per computer)

Requirements: Windows 10/11, about 2 GB of free disk space plus room for
recordings (roughly 30 MB per person per hour), and internet access for Discord.
An NVIDIA GPU makes transcription much faster but is optional.

1. Install the two prerequisites, then open a **new** terminal:
   ```powershell
   winget install --id astral-sh.uv -e
   ```
   ```powershell
   winget install OpenJS.NodeJS.LTS
   ```
2. In the Historia folder, run the installer. `-Shortcut` adds a desktop icon, and
   `-Model large-v3` downloads the transcription model now (about 3 GB) instead
   of at the first transcription:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Shortcut -Model large-v3
   ```
3. Start Historia by double-clicking **`Historia.cmd`** in the Historia folder
   (Explorer). On the very first run it installs everything itself, so steps 2 and
   3 can be just this double-click. After that, every launch updates the
   dependencies if needed and opens the window without a console. For a desktop
   or taskbar icon, right-click `Historia.cmd` → *Show more options* → *Send to* →
   *Desktop (create shortcut)*, or use the `-Shortcut` installer option. From a
   terminal, `uv run historia` also works.

   If something goes wrong at startup, the launcher window stays open with the
   error. Once the window is running, unexpected errors appear in a dialog and in
   the log. A recording keeps running either way.

## 2. Connect Discord (once per group)

Historia joins voice through **your own Discord bot**. Discord only lets a bot see
servers it has been invited to, so each group creates one.

In Historia, open **Discord → Discord setup…** (the wizard also opens by itself
the first time):

1. **Open the Discord Developer Portal** → **New Application** → name it (for
   example *Historia*) → **Create**.
2. **Bot** tab → **Reset Token** → **Copy**. Leave the "privileged intents" off;
   Historia doesn't need them.
3. Paste the token into the wizard and press **Check token**. When Discord accepts
   it, the token is saved in **Windows Credential Manager**, never in a file.
4. **Open invite link** → choose your game server → **Authorize**. You need the
   *Manage Server* permission there; otherwise send the link to the server owner.
   Historia asks only for **View Channel** and **Connect**.
5. The server appears in the wizard's list. Press **Finish**.

Treat the token like a password. If it leaks, press **Reset Token** in the portal
and run the wizard again. **Discord → Forget stored bot token** removes it from
this computer.

## 3. Chronicles

A **Chronicle** is the library for one campaign: a folder holding every session's
audio, records, and transcripts. On start, Historia asks you to create a Chronicle
or open an existing one. Recent Chronicles are listed for one-click opening.

**New Chronicle…** asks only for the campaign name (for example *Strength of
Thousands*). Its folder is created automatically in **Documents\Historia
Chronicles**; the start screen shows the location, and **Change…** picks another.
If a folder with that name exists, Historia adds "(2)" rather than reuse it.

Keep each Chronicle on a local disk you back up. It contains your group's voices
and words, so treat it as private.

## 4. Before each session: consent

Consent is decided **per person, per session**. Before recording, say something
like:

> "I'd like to record tonight's session so Historia can make a transcript for our
> campaign notes. Each of you gets your own audio track; it stays on my computer,
> nothing is uploaded, and transcription happens locally. Is everyone OK with being
> recorded? You can say no now, or ask me to stop recording you at any time."

Only mark someone as consenting after they have said yes themselves.

## 5. Recording

On the **Record** tab:

1. Pick the **Server** and **Voice channel** (lists fill in automatically; channels
   the bot can't join are greyed out). The **Session name** starts as today's date
   (for example *Friday, November 20, 2026*); keep it or type your own.
2. Press **Join channel (does not record)**. The bot joins and the roster shows
   everyone in the channel. **Nothing is recorded yet.**
3. For each person, press **Consents** or **Exclude**. **Start recording** stays
   disabled until every person present has a decision. Bots are excluded
   automatically.
4. Press **Start recording**.
5. To finish, press **Stop recording** and confirm. Wait for the green
   **CAPTURED** banner.

### What the banner means

| Banner | Meaning |
|---|---|
| grey **NOT RECORDING** | Not in a voice channel. |
| orange **CONNECTED — NOT RECORDING** | In the channel; someone still needs a consent decision. |
| blue **READY — NOT RECORDING** | Everyone decided; press Start when the group is ready. |
| red **● RECORDING 1:23:45** | Recording the consenting people. Audio is saved every 30 s. |
| red **FINALIZING** | Saving the last audio. Don't close Historia. |
| green **CAPTURED** | Every track is saved and its checksum verified. Only this banner means "safe". |
| dark red **INTERRUPTED** | Recording ended unexpectedly (reason shown). Everything saved up to that point is safe. Start a new session to continue. |

The **Health** column shows when each person's audio was last saved. If it says
the audio is older than about 45 seconds while recording, the banner turns dark
red: check your disk and connection.

### During the session

- **Someone joins late:** they appear as *pending* and are **not recorded**, and
  an orange alert asks you to check with them. Press **Consents** if they agree;
  recording of them starts at that moment.
- **Someone withdraws consent:** press **Withdraw**. Their track closes
  immediately and the change is logged. Earlier audio of them is kept; deletion is
  a group decision, made outside the app for now.
- **Someone drops and rejoins:** nothing to do. Their consent holds for the
  session, and recording resumes in a new, separate track. Nothing is overwritten.
- **The bot is disconnected or kicked:** the session ends *INTERRUPTED*. Join again
  and start a new session; both sessions are in the Chronicle.
- **Closing Historia while recording** asks first, then saves everything before
  quitting.

## 6. If something goes wrong

- **Historia or Windows crashed during a recording.** Reopen the Chronicle; Historia
  offers to **recover** unfinished sessions. Recovery:
  - verifies every saved chunk;
  - rescues the chunk that was being written, up to its last complete second;
  - marks the session *INTERRUPTED*.

  Nothing is deleted. You can also run it from the **Sessions** tab, or with
  `uv run historia recover --chronicle "<folder>"`.
- **Disk full / write error:** recording stops at once and the session ends
  *INTERRUPTED*. Completed chunks are safe. Free space and start a new session.
- **"undecryptable packets" in Health:** Discord's voice encryption briefly failed
  for that person. A few right after someone joins are normal. Many means their
  audio may be missing: ask them to leave and rejoin the channel.

## 7. Transcription

On the **Sessions** tab, select a session and press **Transcribe selected** (or
**Transcribe all waiting**).

- **Device:** **NVIDIA GPU** (default). Historia does *not* quietly fall back to
  the CPU: if the GPU can't be used, transcription stops at once with a message
  explaining how to fix it, usually by rerunning `scripts\install.ps1`, which
  installs NVIDIA's CUDA libraries. **CPU (very slow)** must be chosen deliberately
  and asks for confirmation. On the CPU, `large-v3` runs at about real time (a
  4-hour session with 5 players can take a day), so use `small` or `base` there.
- **Model:** `auto` = `large-v3` on the GPU (most accurate). `large-v3-turbo` is
  faster with slightly lower accuracy.
- **Language:** leave empty to auto-detect, or set it (e.g. `fr`, `en`) if
  detection picks the wrong language.
- **Progress:** a progress bar and a status line show the session (n of m), the
  stage (loading or downloading the model, transcribing, exporting), the track,
  time elapsed, an estimate of the time left, and the speed. On an RTX 4090,
  expect roughly 20–25× real time over the total length of all tracks. A
  4½-hour session with 5 players took about an hour. When it finishes, the
  status line shows how long it took, and the time is also kept in the log and
  the run record.
- The first transcription downloads the model once (`large-v3` is about 3 GB).
  All queued sessions are transcribed in one go, loading the model only once.
- Transcription runs as a separate process and never touches the recordings. If it
  fails or is stopped, just run it again: each attempt is kept and the session is
  marked accordingly.
- When it finishes, **Open transcript** shows `transcript.md`.
- The transcript can be rebuilt at any time from the saved transcription output,
  without transcribing again:
  `uv run historia export --chronicle "<folder>" --session <id>`. Use this after
  an update that improves the transcript layout.

Fantasy names will often be misspelled; Phase 2 adds the correction tools.

## 8. Where things are

```
<Chronicle folder>\
  chronicle.json
  sessions\<session id>\
    manifest.json        everything about the session (participants, consent, tracks)
    audit.jsonl          every state change, consent decision, and fault, in order
    audio\<person>\<track>\000001.ogg …   30-second Ogg Opus chunks (play in VLC)
    stt\<run>\           raw transcription output per attempt
    transcript\transcript.md      readable transcript
    transcript\segments.jsonl     machine-readable segments with exact audio sources
```

- Application settings: `%APPDATA%\Historia\settings.json`.
- Logs: `%LOCALAPPDATA%\Historia\logs\`. Logs never contain the bot token or
  transcript text.

**Never** share a Chronicle folder publicly or commit it to a code repository.

## 9. Troubleshooting

| Problem | Fix |
|---|---|
| Server list is empty | Invite the bot (Discord setup → Open invite link). |
| Voice channel shows "(no permission)" | Give the bot's role *View Channel* and *Connect* on that channel. |
| "Discord rejected this token" | Copy the token again; **Reset Token** creates a new one and invalidates the old. |
| "Node.js is not installed" | `winget install OpenJS.NodeJS.LTS`, then rerun the installer. |
| "run: npm ci --prefix …sidecar" | Rerun `scripts\install.ps1`. |
| "No usable NVIDIA GPU" or "The NVIDIA GPU could not run transcription" | Rerun `scripts\install.ps1` (installs NVIDIA's CUDA libraries) and update the NVIDIA driver. Without an NVIDIA GPU, choose Device: CPU (very slow) with a small model. |
| Transcription is slow on the GPU | Try `large-v3-turbo`. Check that nothing else is using the GPU heavily (games, other AI tools). |

## 10. Command line (optional)

Everything also works without the window:

```powershell
uv run historia token set
uv run historia chronicle "D:\Campaigns\Thousands" --name "Strength of Thousands"
uv run historia discord
uv run historia record --chronicle "D:\Campaigns\Thousands" --title "Session 12"
uv run historia recover --chronicle "D:\Campaigns\Thousands"
uv run historia transcribe --chronicle "D:\Campaigns\Thousands" --model large-v3
uv run historia export --chronicle "D:\Campaigns\Thousands" --session <id>
uv run historia verify --chronicle "D:\Campaigns\Thousands"
```
