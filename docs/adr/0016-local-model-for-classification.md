# 0016 — Classification runs on a local model

- Status: Accepted (user decision, 2026-11-27)
- Date: 2026-11-27
- Amends: 0015 (the provider used for classification; when consent for text applies)

## Context

ADR 0015 chose a cloud model (Anthropic) behind a provider port. Before any real call
was made, the user decided that discourse classification must not use paid API calls.
The development machine has an RTX 4090 (24 GB); other machines may have less, so the
supported models must not be fixed in code.

On Windows, the practical local runtimes are llama.cpp's `llama-server`, LM Studio and
Ollama. All three serve the OpenAI-compatible Chat Completions API with a JSON schema in
`response_format`. vLLM would need WSL, which the project avoids (CLAUDE.md).

## Decision

1. **Classification uses a local model only.** The window and `historia classify` offer
   no cloud provider. The Anthropic adapter stays in the code, reachable only from
   `historia eval-discourse --provider anthropic`, for the Phase 7 comparison.
2. **One adapter, any local server** (`skills/local_provider.py`): the OpenAI-compatible
   API, with the output schema in `response_format`, temperature 0, and thinking switched
   off through `chat_template_kwargs`. The validator of ADR 0014 still judges every answer.
   Because llama.cpp enforces the schema while generating, each part's schema lists its
   target lines as a fixed sequence (one entry per target, in order): a local model can
   neither skip, repeat or add lines nor stop early, and cannot split a line into parts.
   A retry uses a small temperature, since temperature 0 repeats an answer exactly.
3. **Text cannot leave the computer through it.** Only `localhost`, `127.0.0.1` and
   `::1` are accepted; proxy variables are ignored.
4. **llama-server is started per run** by the classification worker
   (`skills/llama_server.py`), on a free loopback port, with the chosen GGUF file. It is
   stopped at the end, and a Windows job object kills it if the worker is killed, so no
   model stays in video memory. A server the user already runs can be used instead.
   It is started with thinking off (`--reasoning off`), without its chat page
   (`--no-webui`) and without the slots view (`--no-slots`), which can show the prompt;
   at the default verbosity its log holds no transcript text (checked with b12818).
5. **No separate consent for local processing.** Like local transcription (ADR 0005),
   it is covered by the recording consent. The `model_text_consent` gate of ADR 0015
   still applies to any provider that sends text off the computer (`off_machine`).
6. **Provenance**: `run.json` records the server, model file name and size, context size
   and build, in place of prices; cost is zero.
7. **The model is chosen by the bounded fixture evaluation** (plan §6), on this machine,
   and recorded in `docs/plans/phase-3.md`. Any GGUF model can be used; the
   recommendation is not a constraint. Result (2026-11-29, plan §12.1–12.2): Qwen 3.6 27B
   Q4_K_M with skill 1.3.0; about 3 hours for a 4.5-hour session on an RTX 4090.

## Amendment (2026-11-30): finding and downloading the tested models

The user asked for the Classify dialog to offer the tested models and llama.cpp instead
of leaving the operator to find them.

8. **Discovery.** When the dialog opens it looks, without going deeper, in the folder
   chosen for downloads, `%LOCALAPPDATA%\Historia\models`, and a `HistoriaModels` folder
   at the top of any drive: `.gguf` files there or in `models\`, and `llama-server.exe`
   there or in `llama.cpp\<release>\` (newest release first). Empty or missing fields
   are filled in, preferring the recommended model.
9. **A pinned catalog** (`skills/model_catalog.py`): the llama.cpp release (its CUDA build
   and runtime archives) and the four models of §12.1, each with a fixed Hugging Face
   revision or release tag, its exact size and SHA-256 (checked against the files used in
   the evaluation). Any GGUF model can still be chosen; the catalog only makes the tested
   ones easy to get.
10. **Downloads are the only network access outside Discord**, and only on request:
    - HTTPS only, to `huggingface.co`, `hf.co`, `github.com`, `githubusercontent.com` and
      their subdomains, redirects included. Certificates are checked by Windows
      (`truststore`), as Python's own check failed on one of GitHub's CDN chains.
    - A plain GET of a public file: no account, no token, nothing about the user or
      their sessions.
    - Written to `<file>.part`, resumed with a byte range after a stop or a failure, and
      renamed into place only with the exact size and SHA-256; otherwise deleted. A
      `<file>.sha256` beside it makes later checks instant. A different file already at
      that name is never overwritten.
    - Archives are unzipped into a staging folder, refusing entries that would land
      outside it, then renamed to `llama.cpp\<release>`.
    - The dialog asks first (files, total size, sites, folder) and refuses while the
      app is connected to a voice channel, so a large download never competes with
      voice reception. Recording still never depends on it.

## Consequences

- No money, no network, and no agreement to collect; but runs take time, and the
  graphics card is busy (avoid recording or transcribing at the same time).
- Local models are weaker than the largest cloud models: the review queue and the
  check sample matter more.
- Prompt caching across windows depends on the server (llama.cpp reuses the shared
  system prompt with `cache_prompt`).
- The catalog ages: a newer llama.cpp or model needs a new entry, checked by hand
  (size and SHA-256), and an evaluation before it becomes the recommendation.
- To revisit: if no local model passes the fixture gates, or if a cloud provider is
  wanted again (it needs the consent of ADR 0015).
