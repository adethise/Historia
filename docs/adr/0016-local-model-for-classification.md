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

## Consequences

- No money, no network, and no agreement to collect; but runs take time, and the
  graphics card is busy (avoid recording or transcribing at the same time).
- Local models are weaker than the largest cloud models: the review queue and the
  check sample matter more.
- Prompt caching across windows depends on the server (llama.cpp reuses the shared
  system prompt with `cache_prompt`).
- To revisit: if no local model passes the fixture gates, or if a cloud provider is
  wanted again (it needs the consent of ADR 0015).
