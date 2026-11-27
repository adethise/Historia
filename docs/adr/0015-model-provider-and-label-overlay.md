# 0015 — Model provider, consent for cloud text, and the label overlay

- Status: Accepted (user approved the Phase 3 plan, 2026-11-25); amended by 0016
  (classification uses a local model; the consent gate applies to off-machine providers)
- Date: 2026-11-25

## Context

Phase 3 makes the first calls to a language model. Until now no session content left
the machine (ADR 0005), and recording consent covers recording and local processing.
Runs, failures and human corrections need provenance, and deletion must keep working.

## Decision

**Provider.** `skills/provider.py` is a narrow port (one request, one response, one
error type). The first adapter uses the official `anthropic` SDK with structured
outputs. Our own validation decides whether an output is accepted. A run uses one
model: server-side fallback to another model is not enabled, and a refusal or a
truncated answer fails that window visibly. The API key lives in Windows Credential
Manager or the environment, never in a file, a log, or a command line.

**Consent.** Sending transcript text to a provider needs its own agreement, per
participant, session and provider, recorded by the operator in `audit.jsonl`
(`model_text_consent`). The default is no and the latest record wins. Lines of
anyone who has not agreed are withheld from targets and context. No audio, Discord ID or
display name is sent; names spoken in the text are.

**Table roster.** `<Chronicle>/table/roles.jsonl` holds append-only snapshots of who
is GM and who plays whom. It is context for the model, not canon.

**Runs** live in `derived/classify-discourse/<run>/`: `run.json`, and per window the
input, every raw attempt (written before parsing) and the validated result. Only
`completed` runs take effect by themselves, the newest winning. An `incomplete` run
takes effect only if a person chooses it. Pilot runs never do.

**Label corrections** live in `corrections/labels.jsonl`, an append-only journal under
the review lock but separate from `corrections.jsonl`, so that labels never change the
transcript revision. Effective label = the human value if there is one, else the current
run's. Human values survive re-runs. A label whose line text changed is stale, and shown so.

**Projection.** `transcript/labels.jsonl` is rebuildable and has one record for every
line, labelled or not.

**Deletion.** Deleting a participant deletes every classification run of that session
(raw answers mix speakers) and the label events on their lines.

## Consequences

- Operators must obtain a second agreement; a session can be classified in part.
- Text already sent cannot be recalled: withdrawal affects later runs. The provider's
  retention policy applies and the operator guide says so.
- Deleting one participant costs a re-run for the others.
- The shared skill contract is extracted in Phase 4 from two real skills, not here.
