"""Anthropic adapter for the model-provider port (ADR 0015).

- The key is passed in explicitly (so the SDK consults no other credential) and is only
  ever sent to the Anthropic endpoint below. ``ANTHROPIC_BASE_URL`` is ignored on
  purpose: people agreed to text going to Anthropic, not to whatever a variable points at.
- Structured output is requested, but the caller still validates it.
- One model per call: no server-side fallback to another model.
- The SDK is imported on first use: it takes seconds, and the window only needs the names
  and prices below.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from historia.redaction import redact
from historia.skills.provider import ModelRequest, ModelResponse, ProviderError, Usage

if TYPE_CHECKING:
    import anthropic

ENDPOINT = "https://api.anthropic.com"
DEFAULT_MODEL = "claude-opus-5-5"
#: Models offered in the window. Any other id can be used from the command line.
MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
TIMEOUT_S = 600.0
MAX_RETRIES = 3

#: USD per million tokens (input, output, cache read, 5-minute cache write), from the
#: public price list on PRICES_DATE, for prompts under 100k tokens.
PRICES_DATE = "2026-11-25"
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}

_STOP = {"end_turn": "end", "stop_sequence": "end"}


def _kind(e: anthropic.APIStatusError) -> str:
    status = e.status_code
    if status == 400 and "credit balance" in str(e.message).lower():
        return "credit"
    known = {
        400: "bad_request",
        401: "auth",
        402: "credit",
        403: "permission",
        404: "not_found",
        408: "timeout",
        413: "too_large",
        429: "rate_limit",
    }
    if status in known:
        return known[status]
    return "server" if status >= 500 else "other"


_ADVICE = {
    "auth": "the API key was not accepted",
    "permission": "the API key may not use this model",
    "credit": "the Anthropic account has no credit left",
    "not_found": "the model was not found",
    "bad_request": "the request was refused as invalid",
    "too_large": "the request is too large",
    "rate_limit": "too many requests; try again later",
    "server": "the provider had an error; try again later",
    "timeout": "the provider did not answer in time",
}


class AnthropicProvider:
    name = "anthropic"
    off_machine = True
    exact_schema = False  # structured outputs accept minItems of 0 or 1 only

    def __init__(
        self, api_key: str, *, http_client: Any = None, max_retries: int = MAX_RETRIES
    ) -> None:
        if not api_key.strip():
            raise ProviderError("setup", "no Anthropic API key is stored")
        import anthropic

        kw: dict[str, Any] = {} if http_client is None else {"http_client": http_client}
        try:
            self._client = anthropic.Anthropic(
                api_key=api_key.strip(),
                base_url=ENDPOINT,
                timeout=TIMEOUT_S,
                max_retries=max_retries,
                open_telemetry=False,  # never hand transcript text to a trace exporter
                **kw,
            )
        except anthropic.AnthropicError as e:
            raise ProviderError("setup", f"cannot set up the Anthropic client: {_name(e)}") from e

    def describe(self) -> dict[str, Any]:
        import anthropic

        return {
            "provider": self.name,
            "endpoint": ENDPOINT,
            "sdk": f"anthropic {anthropic.__version__}",
            "prices_date": PRICES_DATE,
        }

    def complete(self, request: ModelRequest) -> ModelResponse:
        import anthropic

        try:
            with self._client.messages.stream(
                model=request.model,
                max_tokens=request.max_output_tokens,
                system=[
                    {
                        "type": "text",
                        "text": request.system,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                messages=[{"role": "user", "content": request.user}],
                thinking={"type": "adaptive"},
                output_config={
                    "effort": request.effort,  # type: ignore[typeddict-item]
                    "format": {"type": "json_schema", "schema": request.schema},
                },
            ) as stream:
                message = stream.get_final_message()
                request_id = stream.request_id
        except anthropic.APIStatusError as e:
            kind = _kind(e)
            detail = _ADVICE.get(kind, "the request failed")
            raise ProviderError(
                kind, f"{detail} (HTTP {e.status_code}, {_error_type(e)})", e.request_id
            ) from e
        except anthropic.APITimeoutError as e:
            raise ProviderError("timeout", _ADVICE["timeout"]) from e
        except anthropic.APIConnectionError as e:
            raise ProviderError("network", "could not reach the Anthropic API") from e
        except anthropic.AnthropicError as e:
            raise ProviderError("other", f"unexpected provider error: {_name(e)}") from e
        text = "".join(b.text for b in message.content if b.type == "text")
        u = message.usage
        return ModelResponse(
            text=text,
            stop_reason=_STOP.get(message.stop_reason or "", message.stop_reason or "none"),
            model=message.model,
            usage=Usage(
                input_tokens=u.input_tokens or 0,
                output_tokens=u.output_tokens or 0,
                cache_read_tokens=u.cache_read_input_tokens or 0,
                cache_write_tokens=u.cache_creation_input_tokens or 0,
            ),
            request_id=request_id,
            raw=message.to_dict(mode="json"),
        )

    def cost_usd(self, model: str, usage: Usage) -> float | None:
        return cost_usd(model, usage)


def cost_usd(model: str, usage: Usage) -> float | None:
    price = PRICES.get(model)
    if price is None:
        return None
    counts = (
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_read_tokens,
        usage.cache_write_tokens,
    )
    return sum(n * p for n, p in zip(counts, price, strict=True)) / 1e6


def _name(e: Exception) -> str:
    return redact(type(e).__name__)


def _error_type(e: anthropic.APIStatusError) -> str:
    """The API's error type only: its message could quote the request."""
    body = e.body if isinstance(e.body, dict) else {}
    inner = body.get("error")
    value = inner.get("type") if isinstance(inner, dict) else None
    return value if isinstance(value, str) and value.isidentifier() else "error"
