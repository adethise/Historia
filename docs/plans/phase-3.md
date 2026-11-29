# Phase 3 plan: context-aware discourse classification

Status: approved by the user on 2026-11-25. Progress: §11.

## Context

Phase 2 produced the corrected ("effective") transcript. Phase 3 adds the first
interpretive skill: it describes what kind of discourse each line is, so later
skills can choose their material. It never decides canon and never filters. Input
is noisy French Whisper output with ~8 % word errors, so lines must be read in
context. Evaluation is deliberately bounded (§6).

Decisions: ADR 0014 and 0015. Branch: `phase-3`.

## 1. Assessment of what exists

**Measured on the real session (counts only, no text read):** 4,034 lines, 42,007
words, 5 speakers, 14.6 lines/min, 2,328 lines overlap another speaker. Median line
8 words; 315 lines exceed 25 words and hold 27 % of all words. There are 439 silences
over 3 s and 172 over 5 s.

| Reused as is | Where |
|---|---|
| Stable line IDs (frozen base), revisions, text/speaker in effect | `review/session.py`, `review/fold.py` |
| Append-only journal, atomic files, session lock | `storage/journal.py`, `atomic.py`, `lock.py` |
| Run pattern (`run.json`, raw first, new ID per attempt, `abandoned`) | `transcription/run.py` |
| Worker subprocess with `progress:` / `ERROR:` lines | `gui/sessions_page.py`, `cli.py` |
| Playback, glossary, test sessions, evidence guard | `playback/`, `review/glossary.py`, `tests/support/review.py` |

| Gap | Consequence for Phase 3 |
|---|---|
| No record of who is GM or who plays whom | Without it, GM narration and a player's proposal look alike. Add a small table roster (§5). |
| `effective.jsonl` is an export that can lag the journal | Read through `ReviewSession`, not the file; record the revision. |
| Recording consent covers local processing only (ADR 0005) | Sending text to a provider needs its own recorded consent (§5). |
| `manage.py` ignores `derived/` when deleting a participant | Must be extended, or their words would survive in raw model output. |
| `redaction.py` knows Discord tokens only | Add API keys. |
| Splitting a line creates new line IDs | Children are "unlabelled" until re-run; never guessed from the parent. |

## 2. Approaches compared

| | 1. Per line + context | 2. Summary, then labels | 3. Joint call per window | 4. Whole session cached, ask per window |
|---|---|---|---|---|
| Noisy text | Weak: one line carries the decision | Good, if the summary is right | Good: labels and source together | Good |
| Multi-line exchanges | Re-derived for every line, inconsistently | Good | **Best: one reading labels all its lines** | Good |
| Error propagation | Low | **High: labels inherit a wrong summary** | Medium: stays inside one window | Medium, plus hindsight |
| Ambiguity, evidence | Per line only | Summary drops doubt | Doubt and cited lines in the output | Same as 3 |
| Parallel conversations | Weak | Summary flattens them | Exchanges may interleave | Same as 3 |
| Calls / cost (real session) | ~4,000 calls; highest | 2 × ~52, sequential | **~52 calls** | ~52 plus the whole session read each time |
| Complexity | Low | Highest (two prompts, two schemas) | **Low** | Medium |
| Ease of review | Line by line | By summary | **By exchange, with its lines** | By exchange |

Approach 4 is rejected for a semantic reason too: hours of hindsight would describe
what a line turned out to be, not what it was when said. That is Phase 4's job.

**Selected: 3.** One call per window returns the exchanges (short description
first) and one label set per line. The single call you asked about is enough.

### Failure modes, and what I changed after reconsidering once

| Failure mode | Design response |
|---|---|
| Joke or abandoned plan becomes an event | `sincerity` separate from `act`; `abandoned` and `hypothetical` statuses; hard regression gate; rule flags |
| A wrong description colours its labels | Source is in the same call; descriptions are display-only, never input to another call or skill |
| A running summary spreads one error through the session | **Dropped.** Windows get raw preceding lines instead. They are then independent, parallel and retryable one by one |
| Overlapping windows disagree | **Removed by construction.** Overlap is read-only context; each line is classified in exactly one window, so there is nothing to reconcile |
| Self-reported confidence is unreliable | **Review queue driven mainly by deterministic rules**, confidence second |
| Lines skipped or duplicated in the output | Code validation: every target line exactly once |
| Transcript corrected after the run | Each label stores its text's hash; a mismatch marks it stale |
| Speech in the transcript reads as instructions | Transcript is delimited data; model has no tools; output is schema-bound |

Known weakness kept: a line clarified more than ~25 lines past its window is missed.

## 3. Labels

Five independent dimensions per label set. Values name discourse, not truth.

| Dimension | Values |
|---|---|
| `topic` (1 or more) | `fiction`, `rules`, `table` (logistics, tech), `off_topic`, `unclear` |
| `mode` | `in_character`, `out_of_character`, `narration` (tells what happens in the fiction: GM or a player about their own character), `unclear` |
| `act` | `declare_action`, `propose`, `agree`, `decline` (refuse, retract), `question`, `assert`, `describe`, `instruct`, `interjection`, `other`, `unclear` |
| `sincerity` | `sincere`, `joke`, `sarcasm`, `unclear` |
| `fiction` | `narrated`, `declared` (now, outcome not given), `intended` (later), `hypothetical`, `abandoned` (raised, then dropped or replaced in view), `claimed` (a character says so), `speculated`, `recalled` (retelling earlier play), `none`, `unclear` |

Plus `garbled` (text looks misheard), `confidence` high/low, `because` (lines that
settle the label), `note` (required when low; states the alternative reading).

Changes from your illustrative list, and why:
- **`relevance` becomes `topic`.** Relevance depends on the consumer; topic does not.
- **Joke/sarcasm is a dimension, not an act.** A sarcastic line is also an agreement or a proposal.
- **"Rules clarification" is not an act**: it is topic `rules` + `assert`/`question`.
- **"Mixed" is not a value.** A line can carry several label sets, each with an exact
  `quote` located by code. A quote that can't be located keeps its labels, unanchored and flagged.
- **`recalled` added**: a recap must not look like new events.
- **No lie label.** A lie is `in_character` + `assert` + `claimed`. Truth is Phase 4; mishearing is `garbled`.
- **Rumor** is `claimed` or `speculated` here; Phase 4 names it.

**Event-asserting** is the derived property that matters for safety: `fiction` in
{`narrated`, `declared`} with `sincerity` not joke/sarcasm.

**Exchanges:** per window, numbered, possibly interleaved. Each has a description of
at most 40 words in the session's language, an outcome (`settled`, `open`, `none`, `unclear`)
and a doubt note. Every line belongs to one exchange.

Your baron example: line 1 → `narration/declare_action/abandoned`, because line 3;
line 2 → `decline/sarcasm/none`; line 3 → two label sets, `decline` then `declare_action/declared`;
line 4 → `narration/describe/narrated`, and what the NPC says → `claimed`.

## 4. Windows

- Targets of 60–100 consecutive lines (time order), cut at the longest silence in that
  range. On the real session: 52 windows, median cut silence 6.8 s, none under 1 s.
- 25 context lines before and after, marked "context, do not classify".
- Lines are numbered locally; code maps back to line IDs. The model never sees UUIDs.
- Each line shows time, speaker tag (`GM`, `P2 plays Seryn`), overlap mark, text, and
  silences over 5 s. Excluded lines are omitted.
- Deterministic: same revision and parameters give the same windows. Thresholds are parameters recorded in the run.

## 5. Provider, consent, provenance

**Port** (`skills/provider.py`): `ModelRequest` (system, user, JSON schema, model,
effort, max tokens) → `ModelResponse` (text, raw, stop reason, model returned,
usage, request ID, latency) or `ProviderError(kind, retryable)`. No generic agent or
skill framework.

**Adapter** (`skills/anthropic_provider.py`, official `anthropic` SDK):
- Structured output via `output_config.format`; streaming; `effort: medium` set explicitly;
  cached system block; SDK retries for 429/5xx/network.
- Our own validation is always the judge, whatever the provider guarantees.
- `max_tokens` or `refusal` stops count as failures.
- **Server-side model fallback is not enabled**: a run must be one model. A refusal fails that window only and stays visible.
- Default model `claude-opus-5-5`, configurable. Price table carries a date; unknown model → cost unknown.
- Key in Credential Manager (or `ANTHROPIC_API_KEY`), typed by you, never on a command line.

**Estimated cost per 4.6 h session** (from line counts and current list prices; *not yet measured*):
Opus 5.5 about $7–11, Sonnet 5.5 about half, Haiku 5.5 under $0.50. About 15 min at 4 calls in parallel.
The window shows the estimate before starting.

**Cloud-text consent.** Per session and participant, the operator records "agrees that
transcript text (never audio) goes to <provider>" in `audit.jsonl`. Default is no.
Lines of anyone who has not agreed are withheld: neither classified nor shown as context,
and reported as withheld. Display names and Discord IDs are never sent (names spoken in the text are).

**Table roster.** `<Chronicle>/table/roles.jsonl`, append-only snapshots: person → GM/player/unknown, characters.
Asked once, prefilled afterwards. Optional, with a warning. The run records the snapshot used.

**Glossary.** Canonical names and unambiguous misheard forms go in the prompt as reading help
(revision recorded). The prompt forbids rewriting the transcript. No entity skill.

**Run layout** (`sessions/<id>/derived/classify-discourse/<run>/`):

```text
run.json                    skill id/version, prompt + schema hashes, provider, model, parameters,
                            base id, transcript revision, journal hash, roster, glossary revision,
                            withheld lines, window plan, status, usage and cost totals
windows/w001/input.json     target and context line IDs, text hashes, rendered prompt
windows/w001/attempt-1.json raw response, stop reason, usage, request ID; written before parsing
windows/w001/result.json    validated output + warnings, or the validation errors
```

- Invalid output: one retry, then that window is `failed`. Every attempt is kept.
- Hard errors (bad JSON, enum, missing/duplicate/unknown line) fail the attempt. Soft ones (unlocatable quote, bad `because`) drop the field with a warning.
- Statuses: `running`, `completed`, `incomplete`, `failed`, `cancelled`, `abandoned`. Retrying an `incomplete` run redoes only its missing windows.
- Only `completed` runs take effect on their own (newest wins). An `incomplete` run counts only if you choose "Use this run", which is recorded. Pilot runs never count.
- Holds the session lock; reads the review read-only; never touches audio, STT, or recording.

**Human label corrections** (`corrections/labels.jsonl`): separate append-only journal under the existing review lock,
so labels never change the transcript revision. Events `set`, `accept`, `use_run`, each with undo:
author, time, before/after, run ID, text hash, reason.
- Effective label = human value if any, else the current run's. Human values survive re-runs.
- If the line's text changed since, the label is shown as stale.

**Projection** `transcript/labels.jsonl`: one record for **every** line, including unlabelled, withheld and stale ones,
with origin (model / accepted / corrected). Nothing is filtered; Phase 4 declares what it selects.

## 6. Bounded evaluation

**Fixtures** (`tests/fixtures/discourse/`, invented, mostly French): about 12 exchanges, ~150 lines. Your nine cases,
plus recap of past events, GM retraction, and two interleaved conversations. Expected labels give
accepted values per dimension, plus `must_not` for dangerous readings. Prompt examples never reuse fixtures.

**Regression** (`pytest -m llm`, opt-in, roughly $1 per pass): fixtures through the real pipeline.
- **Gate 1 (hard): zero dangerous errors** in two consecutive passes. Dangerous = a line whose expected reading is not event-asserting is labelled so.
- Gate 2: agreement ≥ 85 % on `mode` and `fiction`, over lines with a clear expected value.
- No gate on `act`, `topic`, `confidence`; reported only.
- Limits: small, invented, written by the same author as the prompt; catches regressions, does not estimate real accuracy.

**Budget, then stop:** at most two prompt revisions on fixtures and one after the real check. One pass each on Sonnet 5.5 and Haiku 5.5,
recorded for your cost choice, with no tuning. What still fails is documented.

**Your review: 24 spans** (seeded; filter in the window): 12 event-asserting, 6 joke/hypothetical/abandoned, 6 low-confidence.
*Decision it supports:* may Phase 4 treat event labels as usable by default? ≤ 1 dangerous error in the 12 → yes.
2 or more → one prompt revision, then Phase 4 treats them as hints until accepted.
Even 0 of 12 only bounds the true rate below ~22 %; this is a sanity check, not an accuracy figure.

## 7. Reviewer workflow (new "Discourse" tab)

- Shares the session (and lock) open in the Review tab. "Classify…" shows consent, roster, model and cost, then runs in the background.
- Left: exchanges in time order with description, outcome and flag count; expand to lines with label chips. Right: labels of the selected line (combos), note, cited lines highlighted, model value vs. correction, history, Play.
- Opens on **Needs a look**, dangerous first:
  1. event-asserting and (low confidence or garbled);
  2. contradictions: non-GM `narrated`; `fiction` set without topic `fiction`; `out_of_character` + `declared`; joke + `declared`;
  3. other low confidence; stale or unlabelled lines.
- `A` accepts a whole exchange; a multi-selection changes one dimension at once; Ctrl+Z undoes; Space plays. Other filters: All, Event-asserting, Jokes, Corrected, Check sample.
- Nothing needs approval for later phases: unreviewed labels are effective with origin `model`.

## 8. Increments

Each ends with `uv run pytest` passing, exact results reported, and a commit. The raw-evidence guard
(`tests/support/review.py`) runs in every run/label test.

| # | Increment | Guards against | Key tests |
|---|---|---|---|
| 0 | Plan, ADRs, roadmap note | undocumented decisions | doc link check |
| 1 | Labels, schema, validator, window planner (`skills/classify/`) | lines lost, doubled or attached to the wrong ID | hypothesis: every line in exactly one window; validator rejects each hard error; schema file matches constants; quotes with accents and repeats |
| 2 | Provider port, fake, Anthropic adapter, key storage, redaction | key leak; truncated or refused output accepted | stubbed SDK client: refusal, max_tokens, 401, 429, network; key never in logs, run files, argv |
| 3 | Consent events, roster, withheld lines | text sent without agreement | default none; a withheld line appears in no request; withdrawal affects the next run; no Discord ID or display name in a prompt |
| 4 | Run engine, `historia classify` | partial or failed run taking effect; evidence touched | crash mid-run → `abandoned`, resumes; invalid then valid; raw saved before parsing; 1 of 5 windows fails → not effective; provenance complete |
| 5 | Label journal, fold, projection | correction lost on re-run; wrong text labelled | re-run keeps human values; text edit → stale; split → unlabelled; undo; transcript revision unchanged; projection holds every line |
| 6 | Deletion and export cover runs and labels | a deleted person's words surviving in model output | participant deletion removes every run of the session (previewed) and their label events; crash/resume; single-run deletion |
| 7 | Discourse tab | UI differing from the journal | pytest-qt: accept, correct, restart, undo, filters, worker failure shown, read-only mode |
| 8 | Fixtures, scoring, `-m llm`; final prompt | events invented from jokes | scorer on hand-made outputs, then the live gates (§6) |
| 9 | Operator guide, architecture, CLAUDE.md; offscreen renders | — | `uv run pytest`, `-m slow`, sidecar tests |
| 10 | **Human checkpoint** | — | pilot of 3 windows, full run, 24-span check |

Increments 1–7 and 9 need no key and no real data; 8's live part needs the key; 10 needs the key and consent.
Phase 3 closes when: the fixture gates pass, the real session is classified, the 24 spans are judged, corrections persist, and review time and real cost are recorded.

**Critical files.** New: `skills/provider.py`, `skills/anthropic_provider.py`, `skills/classify/{schema,windows,prompt,validate,run,labels}.py`
(+ `prompt.md`), `gui/discourse_page.py`. Changed: `cli.py`, `secrets_store.py`, `redaction.py`, `settings.py`, `review/manage.py`,
`gui/main_window.py`, `gui/manage_dialog.py`, `pyproject.toml` (add `anthropic`, marker `llm`).

**End-to-end verification:** fake-provider session through CLI and window (classify → review → correct → re-run → export → delete participant)
with evidence hashes unchanged; then the live gates; then increment 10.

## 9. ADRs to file

- **0014 Discourse classification.** Joint call per window; disjoint targets with read-only context; five dimensions, spans by quote;
  descriptions are never evidence or input; labels never gate; rejected approaches 1, 2, 4 and carried summaries.
- **0015 Model provider, cloud text, and label overlay.** Provider port and Anthropic adapter; per-participant consent for text;
  one model per run, no fallback; run layout and which runs take effect; separate label journal; deletion scope.

## 10. Known, inferred, untested

- **Known:** session shape and window cuts (measured); list prices; structured-output limits; repository contracts.
- **Inferred:** token and cost estimates; 25 context lines suffice for most clarifications; the roster helps separate GM from player.
- **Untested:** classification quality on this French transcript; size of the "Needs a look" list (aim ≤ 10 % of lines); refusals on violent fiction; whether a cheaper model passes the gates.

**Out of scope:** canon, claims, entities, batch API, second provider, shared skill runner, whole-session context, automatic re-runs.

## What I need from you (not technical, none blocks increments 1–7)

1. An Anthropic API key (Console, billed separately from a Claude plan), entered by you in Historia before increment 8.
2. The group's agreement to send transcript text to Anthropic, before increment 10.
3. Who is GM and who plays whom, entered once in the window.
4. At the checkpoint: the 24 spans, and the model choice given the recorded cost and fixture results.

## 11. Implementation status

| # | Increment | Status | Main tests |
|---|---|---|---|
| 0 | Plan, ADRs, roadmap note | done | — |
| 1 | Labels, schema, validator, windows | done | `tests/skills/test_windows.py`, `test_validate.py` |
| 2 | Provider port, Anthropic adapter, key | done | `test_anthropic_provider.py`, `tests/test_secrets.py` |
| 3 | Text consent, roster, withheld lines | done | `test_consent_and_table.py` |
| 4 | Run engine, `historia classify` | done | `test_run.py`, `test_cli_classify.py` |
| 5 | Label journal, fold, projection | done | `test_labels.py` |
| 6 | Deletion and export | done | `tests/review/test_manage_skill_runs.py` |
| 7 | Discourse tab | done | `tests/gui/test_discourse_page.py` |
| 8 | Fixtures, scorer | done; **live gates not run** (no API key yet) | `tests/evaluation/test_discourse_fixtures.py` |
| 9 | Docs, full suites, renders | done | — |
| 10 | Human checkpoint | open | — |

Deviations and details settled while building:
- **Fixtures** are 13 exchanges, 141 lines: 85 that must not assert an event, 38 that
  must. They run joined into one session (two windows), so topic changes are tested too.
- **Runs are numbered.** "Newest" follows the run number, because clocks can repeat.
- **A cost limit** ($20 by default) stops a run before the next window.
- **Pilots can be previewed** in the window, read-only, human labels hidden.
- **Resume** requires byte-identical input: text, agreements, seats and names.
- **Deleting a participant** also clears the model's notes from the label events that
  stay, since a note may paraphrase anyone.
- **A label's quote that is not found** keeps its label, flagged.

Dry run on a local copy of the real session with a fake model (nothing sent): 52 windows
of 60–100 lines covering all 4,034 lines once; input built in 0.2 s; tab opens in 0.5 s;
accepting 100 lines takes 0.5 s. Estimated cost: Opus 5.5 $9.68, Sonnet 5.5 $4.84,
Haiku 5.5 $0.24. The estimate's output size is a guess until a real run.

### Not verified
- Anything about classification quality: no real model has been called.
- The structured-output schema against the real API (complexity limits), and real token
  counts and cost.
- The Discourse tab on a real display; renders were checked offscreen with invented text.
- The size of "Needs a look" on real labels.

### Checkpoint steps
1. Set the API key (Models menu). Run `uv run historia eval-discourse --passes 2`
   (about 4 calls, invented text only). At most two prompt revisions, then stop.
2. Optionally one pass each with `--model claude-sonnet-5-5` and `claude-haiku-5-5`.
3. Record the group's agreement and roles; run the three-excerpt pilot; read it.
4. Classify the session; note cost and time; go through "Needs a look"; judge the
   24-line check sample.
5. Record results here and close the phase.

## 12. Revision: local models only (2026-11-27)

The user decided that classification must not use paid API calls, and asked to check
feasibility, quality and tagging with a local model on the RTX 4090, with the supported
models kept flexible. Decision: ADR 0016. Work on branch `phase-3-local`.

What changed:
- `skills/local_provider.py`: one adapter for any OpenAI-compatible server on this
  computer (llama-server, LM Studio, Ollama); loopback only, proxies ignored, schema in
  `response_format`, temperature 0, thinking off.
- `skills/llama_server.py`: llama-server started per run on a free loopback port, stopped
  after; a job object kills it if the worker is killed.
- Classify dialog: roles and the model (GGUF file and llama-server, or a running server).
  No agreement column, no API key, no cost; progress shows the time left.
- `historia classify` and `eval-discourse` take `--model-file/--server-exe` or
  `--server-url`; `eval-discourse --provider anthropic` remains for comparisons.
- A resumed run must use the same model.

Evaluation plan, still bounded (§6): the fixture gates for each candidate below, one pass
each (temperature 0 makes a second pass identical), then the three-excerpt pilot and a
full run on a copy of the real session, reported as counts (validation failures, time per
part, label distribution, share of "needs a look"). The tags themselves are judged by the
user in the Discourse tab.

Candidates (Q4 GGUF from huggingface.co/unsloth; all fit 24 GB with a 32k context):
Gemma 4 26B-A4B (mixture of experts), Qwen 3.6 27B (dense), Mistral Small 3.2 24B
(French), Gemma 4 12B (smaller cards).


### 12.1 Results (2026-11-28)

Runtime: llama.cpp b12818 (Windows, CUDA 13.5 build, works with the 13.4 driver), files in
`D:\HistoriaModels`, each model checked against Hugging Face's SHA-256. Server flags added
after checking `--help`: `--reasoning off`, `--no-webui`, `--no-slots` (the slots view can
show the prompt). At the default verbosity the server log held none of the fixture text
(13 probe words, 0 found, every model). JSON-schema output worked with every model:
apart from one Mistral answer that skipped a line, every answer passed validation on the
first attempt.

Fixture gates (13 fixtures, 2 parts; gate: no dangerous error, mode and fiction ≥ 85 %):

| Model (Q4) | Prompt | Dangerous | Mode | Fiction | Refused parts | Output tok/s | VRAM peak* |
|---|---|---|---|---|---|---|---|
| Gemma 4 26B-A4B UD-Q4_K_XL | 1.0.0 | 7 | 85 % | 91 % | 0 | 136 | 23.1 GB |
| Gemma 4 26B-A4B | 1.1.0 | 4 | 85 % | 92 % | 0 | 130 | 21.6 GB |
| Qwen 3.6 27B Q4_K_M | 1.0.0 | 2 | 97 % | 98 % | 0 | 47 | 21.6 GB |
| Qwen 3.6 27B | 1.1.0 | 2 | 97 % | 100 % | 0 | 45 | 21.8 GB |
| **Qwen 3.6 27B** | **1.2.0** | **1** | **100 %** | **98 %** | 0 | 45 | 21.7 GB |
| Mistral Small 3.2 24B Q4_K_M | 1.2.0 | 4 | 78 % | 91 % | 1 of 2 | 55 | 22.8 GB |
| Gemma 4 12B Q4_K_M | 1.2.0 | 10 | 85 % | 67 % | 0 | 90 | 11.9 GB |

\* whole card, other programs included (about 3.5 GB; 10.5 GB for the first Gemma run).

Prompt revisions (both allowed on fixtures are used):
- 1.1.0: announcing a roll is `rules`/`none`; the line that takes something back is
  `decline`/`none`; `mode` and `fiction` must agree; judge `mode` line by line.
- 1.2.0: a character's spoken words are `claimed` or `none`, never an event (1.1.0 had let
  `in_character` go with `narrated`, which made an NPC's threat and a character's order
  dangerous errors).

What still fails with Qwen 3.6 27B / 1.2.0: one dangerous error, `07-ic-lie:7`, a player
announcing a bluff roll right after the in-character lie, labelled as a declared action
(1.1.0 had it right; 1.2.0 brought it back). Also wrong but not dangerous: one sarcasm
labelled as a joke, one joke labelled `abandoned` instead of `none`, one speculation
labelled `claimed`. No model passes the gate as written; Qwen misses it by one line on a
case where a declared bluff is arguable. The other models fail in the same places as Qwen
did before the revisions: the GM voicing an NPC labelled as narration, a recap or a
retraction labelled as newly narrated.

Real session (a copy of the 2026-11-21 session in the scratchpad, never the Chronicle;
roles given by the user), the pilot's three parts (9, 27, 44; 248 target lines), counts only:

| | Gemma 4 26B-A4B (1.0.0, roles) | Qwen 3.6 27B (1.0.0, roles) |
|---|---|---|
| Validation failures / retries | 0 / 0 | 0 / 0 |
| Seconds per part | 90–125 (mean 107) | 233–315 (mean 288) |
| Output tokens per part | ~14,300 | ~13,000 |
| Mode | out of character 100 % | out of character 71 %, narration 25 %, in character 4 % |
| Fiction | none 67 %, hypothetical 11 %, narrated 9 % | none 61 %, narrated 19 %, declared 8 % |
| Low confidence / garbled | 10 / 2 | 18 / 18 |
| Labels given to context lines (ignored) | 77 warnings | 75 warnings |

Gemma labels every real line out of character, even the GM lines it calls `narrated`: it
collapses on long parts, and is not usable. Qwen's labels are coherent: GM lines split
between narration (53) and talk as themself (52); players' actions are `narration/declared`;
characters' speech is `in_character/claimed`. The session is about half rules (41–44 %
`rules` topic, Kingmaker kingdom turns).

Estimate for a full run of that session with Qwen: 52 parts × ~290 s ≈ **4 h 10 min** on
the RTX 4090 (the GPU is busy all that time). Gemma 26B-A4B would take ~1.5 h but is not
usable.

Recommendation: **Qwen 3.6 27B (Q4_K_M, 16.8 GB)** with prompt 1.2.0. Cards with less than
~20 GB of free video memory need a smaller model, and none tested passes: Gemma 4 12B
fails badly on fiction status. Still to do: the full run, with the user judging its tags
in the Discourse tab (the one revision allowed after the real check).

### 12.2 Full real run and the schema fix (2026-11-29)

The full run of the copy with Qwen 3.6 27B (prompt 1.2.0) ended **incomplete**: 39 of 52
parts, 2,990 lines, 632k tokens. The 13 failed parts lost lines in the same few ways:
- the model numbered its answer as if the targets started at 1 and stopped at the line
  equal to the target count (targets 26–95, answer 26–70: exactly 25 missing, 7 parts);
- it labelled context lines too (750 ignored labels over the run) and skipped targets;
- twice it stopped after 5 and 18 entries.
The retry was useless: at temperature 0 the second answer was byte-identical to the first
(about 35 minutes of GPU time lost).

Fix (skill 1.3.0, schema 2, the one revision allowed after the real check):
- for a provider that enforces the schema while generating (`exact_schema`, the local
  one), each part gets a schema whose lines are a fixed sequence (`prefixItems`, `n` a
  `const`): entry i is target line i, once. Skipping, repeating, labelling context lines
  and stopping early become impossible. A minimum count alone was tried first: the model
  then repeated one line and skipped another;
- such a model cannot split a line into parts any more; the full run had none (2,990
  lines, 2,990 entries);
- a retried attempt uses temperature 0.4 instead of repeating the request;
- the prompt names the target range ("lines 26 to 95") and says not to label the others.

Results with 1.3.0: fixtures, 1 dangerous error (the same bluff roll, `07-ic-lie:7`),
mode 100 %, fiction 99 %, both parts accepted. The 13 parts that had failed: all accepted
on the first attempt, 0 warnings, 160–230 s per part (mean 197). A full run of that
session is now about 52 × 200 s ≈ **2 h 55 min**.

Labels of the 39 + 13 parts, counts only (GM = gbfree, roles from the user): GM lines are
narration/narrated (483 + 67) or talk as themself (628 + 188); players' actions are
`narration/declared`; characters' speech `in_character/claimed`. In every run `garbled`
and low `confidence` have the same count: the model sets them together, so neither says
more than the other.
