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

Fantasy names will often be misspelled: correct them in the **Review** tab
(next section).

## 8. Reviewing and correcting a transcript

The **Review** tab (or **Review selected** on the Sessions tab) shows a
transcribed session one sentence per line. Corrections never change the
recordings or the original transcription: they are stored separately, with who
made them, when and why, and every change can be undone.

**What a review is for.** Fixing **proper nouns**: names of characters, places,
creatures, items. Later analysis can read past a few wrong words in a sentence,
but it cannot guess a name it never heard. You do **not** need to read or mark
every line.

**1. Check names (start here).** The **Check names (N)** button lists words the
speech-to-text did not know (no French or English dictionary has them), grouped
when they sound alike: *Vugim, Wugim, Vouguim, guim…* on one card. For each card:
- double-click a row (or Space) to hear it;
- type or pick the right spelling;
- untick the rows that are something else;
- **Apply this spelling**: the glossary learns the name and its misheard forms,
  and every ticked row is corrected. If the spelling heard was already right,
  this just confirms the name;
- **Not a name**: ordinary words, correctly heard. Remembered in every session;
- **Fix line…**: opens the selected row's line in the editor, for a fix that is
  not a name swap (*les Nasashi* → *Valérie elle est naze à chier*). It is an
  ordinary text correction; the cards update after you save;
- **Skip**: decide later (not remembered: the card comes back).

A name heard as two words is fixed as a whole: for *on va voir vous guip*,
typing *Vugim* replaces *vous guip*. The row shows exactly which words it will
replace. Only spellings close to the name start ticked; ordinary words that
merely look alike never do.

**Odd words.** Words heard only once, in lowercase, that sound like no glossary
name are nearly always ordinary words misheard (*attirément*, *couleuration*).
They are not counted in **Check names (N)** and get no card of their own: the
last entry, **Odd words, heard once**, lists them all with their sentence. Scan
the list, untick any that is really a name (then use **Fix line…** on it), and
press **Mark ticked as not names**. The transcript is not changed; the words are
remembered as not names in every session.

**2. Read where it matters.** Lines that still contain an unchecked name are
marked ◆ and listed by **Show → Names to check**. In the right panel the
unchecked word is highlighted in orange; click any word to hear it. The **?**
button at the end of the filter row lists what every mark means (◆ name to
check, ✎ corrected, ⊘ excluded, …); it closes on the next click.

**Hearing a line.** Select a line and press **Space**: you hear that speaker's
own microphone for the line, with 0.3 s before and after.
**Shift+Space** plays everyone at once, which helps to tell who was speaking.

**Correcting a line.** Fix names and words that change the meaning; small slips
can stay. Once a line is corrected, the panel also shows what speech-to-text
heard.

| Key or button | Does |
|---|---|
| Enter, type, **Ctrl+Enter** | Correct the text (Esc cancels) |
| **Set speaker** | Attribute the line to another participant (the audio stays on the microphone it was heard on) |
| ◀ start / start ▶ / ◀ end / end ▶, **Save time** | Move the line's start or end by 100 ms; Play checks the new span before you save |
| Click a word, **Split before selected word** | Split a line that holds two utterances |
| **R** | Optional: mark a line you checked word by word, and go to the next one |
| **U** | Mark it unclear (inaudible or ambiguous); this is a valid final answer |
| **Exclude ▾** | Hide a line: bleed (heard on someone else's mic), a voice that is not a participant, noise |
| **Ctrl+Z**, or **Revert selected change** in the history | Undo, as a new revision |

Pick a **Reason** (optional) before saving: it is recorded with the correction.
The first time you save, Historia asks for your name (the **Reviewer** field).

When you correct a name by hand (*Bielda* → *Bielna*, *tetsuwirm* →
*tatzlwyrm*), a strip offers **Add to glossary**, keeping the misheard spelling
as a known variant. **Add and find others** lists every other place it was heard,
each with a checkbox and Play. **Suggestions…** lists the known misheard names
found in this session. Applying changes only the ticked words, as one batch that
can be undone in one go.

**The glossary** (**Glossary…**) holds the campaign's names and their misheard
forms. It belongs to the Chronicle and is also copied to your user profile
(`%APPDATA%\Historia\glossaries\`). Restoring an older backup of a session or
of the whole Chronicle therefore does not lose names you taught it: Historia
restores them when the Chronicle opens and tells you so. Rename, retire, mark a
form as an ordinary word (★), export, or import (merge) it there. Names you
taught it are found in later sessions straight away.
- **Retire** keeps a name in the list, inactive (no suggestions, no hints), and
  **Retire / restore** brings it back.
- **Remove…** is for a name added by mistake. It asks first, then the name and
  its misheard forms are gone for good: not listed, not restorable, and not
  brought back by restoring a backup. Its spellings may come back as names to
  check. Corrections it already made in transcripts stay; undo them from the
  line's history if needed.

**Other filters** (**Show**):
- **Bleed**: the same words on two microphones at once.
- **Audit sample**: **Create audit sample** picks 100 random lines spread over
  speakers and the session. Reviewing them carefully (R) gives an honest measure
  of transcription quality, and reference text for `historia eval`.
- **Corrected**, **Unclear**, **Excluded**.

**Names are never given to Whisper as hints.** Tests on a real session showed that
hints make it lose speech (`docs/plans/phase-2-hint-evaluation.md`). Names are fixed
here, in review.

**Exporting.** **Export corrected transcript** writes `effective.md` and
`effective.jsonl` next to the original `transcript.md`, which is never changed.
The corrected transcript is what later analysis reads.

**Export and delete files** (Sessions tab → **Manage…**).
- **Export** chosen parts to a .zip.
- **Delete** derived files (they can be rebuilt), an extra transcription run,
  one participant's data (for example, at their request after the session), or
  the whole session.
- Every action first shows a **preview** of every file and what will happen to
  it. Deleting recordings or review work asks you to type the session title.
- Deletions are logged in `deletions.jsonl` (counts only, no text).
- Deleting one participant removes their audio and their words everywhere in
  that session and keeps everyone else's untouched. If it is interrupted,
  **Resume unfinished deletion** finishes it.

## 9. Classifying the discourse (optional, local)

The **Discourse** tab labels every line with what kind of speech it is: voice (in
character, out of character, narration), what it does, tone (joke, sarcasm), and its
status in the fiction (narrated, declared, hypothetical, abandoned, claimed…). Labels
describe; they never decide what is canon, and nothing is ever hidden because of them.

**It runs on this computer.** A local language model does the work: nothing is sent
anywhere and nothing is billed. It uses the graphics card for a while, so do not run it
during a recording or a transcription.

**Once:** get llama.cpp and a model. In **Discourse → Classify…**, press **Download…**.
It lists llama.cpp and the models Historia was tested with, their size, and which are
already installed. Choose a folder (by default `HistoriaModels` on the drive with the
most free space), keep the ticked rows, and press **Download**; it asks before starting.

- Files come from huggingface.co and github.com. Nothing about you or your sessions is
  sent. Each file is checked against its known checksum and refused if it differs.
- **Stop** keeps what was downloaded; **Download** again resumes where it stopped.
- It is refused while Historia is connected to a voice channel.
- Recommended for a 24 GB card: **Qwen 3.6 27B** (16.8 GB). It needs about 18 GB of the
  card's memory while it runs, and takes about 3.5 minutes per part on an RTX 4090
  (about 3 hours for a 4.5-hour session). Gemma 4 12B (7.1 GB) fits a 12–16 GB card but
  makes many more errors (`docs/plans/phase-3.md` §12.1).

When the dialog opens, it fills in `llama-server.exe` and a model it finds in that folder,
in `%LOCALAPPDATA%\Historia\models`, or in a `HistoriaModels` folder at the top of any
drive, preferring the recommended model. Any other `.gguf` model can be chosen with
**Browse…**; the line under the model says whether it is one of the tested ones.

A model server you already run on this computer (LM Studio, Ollama, llama-server) can be
used instead: choose **Use a model server already running on this computer** and give
its address.

**Classifying a session**
1. Review the names first (section 8): the model reads the corrected transcript.
2. **Discourse → Classify…** Say who is game master and who plays whom (asked once,
   remembered for the campaign). Check `llama-server.exe` and the model file.
3. **Save and check** shows the size of the work. **Try three excerpts first** runs a
   short pilot you can preview under **Labels from**; its labels never count.
4. **Start classification.** It runs in the background and shows the time left. The
   model is loaded for the run and unloaded at the end, or when you press **Stop**.

If some parts fail, the labels in effect do not change; **Retry missing parts** runs the
model again only for those (choose the same model). **Stop** keeps finished parts. A
complete run takes effect by itself. Choosing another run under **Labels from** is
recorded and can be undone.

**Looking at the labels.** You do not need to read everything, and nothing needs your
approval before later steps: labels nobody looked at are marked as the model's.
- The tab opens on **Needs a look**, the riskiest first: events read from misheard or
  uncertain text, then contradictions, then doubts. Flagged lines are bold (⚑) inside
  their exchange.
- The italic description of an exchange is the model's, for orientation. It is not
  evidence. Play the line (Space) when in doubt.
- **A** accepts the exchange and goes to the next. To correct, select one or more
  lines and change a list on the right: it is saved at once. **Ctrl+Z** undoes the last
  change, whatever it was.
- Your labels survive new classifications. If a line's text is corrected later, its
  label is marked ≠ until someone looks again.
- **Check sample** picks 24 lines to judge once per classification; the counter shows
  how many "events" were wrong.

**Export labels** writes `transcript\labels.jsonl`, with every line. Deleting one person's
data also deletes every classification run of that session, because the model's answers
mix speakers; labels set by people for the others stay.

## 10. Where things are

```
<Chronicle folder>\
  chronicle.json
  sessions\<session id>\
    manifest.json        everything about the session (participants, consent, tracks)
    audit.jsonl          every state change, consent decision, and fault, in order
    audio\<person>\<track>\000001.ogg …   30-second Ogg Opus chunks (play in VLC)
    stt\<run>\           raw transcription output per attempt
    transcript\transcript.md      readable transcript (as transcribed, never edited)
    transcript\segments.jsonl     machine-readable segments with exact audio sources
    transcript\effective.md       corrected transcript (Review → Export)
    transcript\effective.jsonl    corrected lines, each linked to its audio and original
    transcript\labels.jsonl       discourse labels in effect (Discourse → Export labels)
    corrections\                  review: frozen lines, corrections.jsonl, audit sample,
                                  labels.jsonl (labels set or accepted by people)
    derived\classify-discourse\<run>\   what the model was given and its raw answers
  table\roles.jsonl              who is game master, who plays whom
  glossary\glossary.jsonl        the campaign glossary (names and misheard forms)
  evaluation\runs.jsonl          quality measurements (historia eval), failures included
  deletions.jsonl                what was deleted, when, by whom (no content)
```

- Application settings: `%APPDATA%\Historia\settings.json`.
- Glossary copy: `%APPDATA%\Historia\glossaries\<Chronicle id>\glossary.jsonl`.
- Logs: `%LOCALAPPDATA%\Historia\logs\`. Logs never contain the bot token or
  transcript text.

**Never** share a Chronicle folder publicly or commit it to a code repository.

## 11. Troubleshooting

| Problem | Fix |
|---|---|
| Server list is empty | Invite the bot (Discord setup → Open invite link). |
| Voice channel shows "(no permission)" | Give the bot's role *View Channel* and *Connect* on that channel. |
| "Discord rejected this token" | Copy the token again; **Reset Token** creates a new one and invalidates the old. |
| "Node.js is not installed" | `winget install OpenJS.NodeJS.LTS`, then rerun the installer. |
| "run: npm ci --prefix …sidecar" | Rerun `scripts\install.ps1`. |
| "No usable NVIDIA GPU" or "The NVIDIA GPU could not run transcription" | Rerun `scripts\install.ps1` (installs NVIDIA's CUDA libraries) and update the NVIDIA driver. Without an NVIDIA GPU, choose Device: CPU (very slow) with a small model. |
| Transcription is slow on the GPU | Try `large-v3-turbo`. Check that nothing else is using the GPU heavily (games, other AI tools). |
| "Playback unavailable" in Review | Check that Windows has an output device (speakers or headset). Review and corrections work without sound. |
| Review says "Read-only" | The session is open in another Historia window. Close it there. |
| "corrections could not be applied" in Review | The correction journal was edited or damaged; `uv run historia review status …` lists them. Nothing was guessed. |

## 12. Command line (optional)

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
uv run historia review status --chronicle "D:\Campaigns\Thousands" --session <id>
uv run historia review export --chronicle "D:\Campaigns\Thousands" --session <id>
uv run historia review history --chronicle "D:\Campaigns\Thousands" --session <id> --line <line id>
uv run historia eval baseline --chronicle "D:\Campaigns\Thousands" --session <id>
uv run historia eval stt --chronicle "D:\Campaigns\Thousands" --session <id> --name plain
uv run historia eval stt --chronicle "D:\Campaigns\Thousands" --session <id> --name hotwords --glossary-hotwords
uv run historia classify --chronicle "D:\Campaigns\Thousands" --session <id> --by "Your name" --model-file D:\Models\model.gguf --server-exe D:\llama.cpp\llama-server.exe
uv run historia eval-discourse --model-file D:\Models\model.gguf --server-exe D:\llama.cpp\llama-server.exe
```

`historia classify` runs the classification of section 9 with a local model; without
model arguments it uses the choice saved in the Discourse tab. `historia eval-discourse`
scores a model on invented conversations (`tests\fixtures\discourse`).

`historia eval` measures transcription quality against the lines reviewers
corrected or marked reviewed (and the audit sample). `baseline` scores the
original run. `stt` decodes each of those lines again under a candidate setting.
It re-decodes short clips, which is not how a real transcription works, so use it for
comparisons only and never to choose hints (ADR 0013). Compare two `stt` runs made the
same way, for example `plain` against `hotwords`: look at name precision and recall and at **damage** (how many lines a
reviewer confirmed would change). Every result, failed runs included, is kept in
`evaluation\runs.jsonl` inside the Chronicle.
