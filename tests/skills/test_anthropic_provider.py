"""Guards against: a key leak, text sent elsewhere, truncated or refused output accepted.

The real SDK runs against a local transport: no network, no key.
"""

import json

import anthropic
import httpx2
import pytest

from historia.skills.anthropic_provider import (
    DEFAULT_MODEL,
    ENDPOINT,
    MODELS,
    PRICES,
    AnthropicProvider,
)
from historia.skills.provider import ModelRequest, ProviderError, Usage

KEY = "sk-ant-" + "test" * 8  # not a real key
REQUEST = ModelRequest("system text", "user text", {"type": "object"}, DEFAULT_MODEL)


def sse(stop_reason: str = "end_turn", text: str = '{"a": 1}') -> bytes:
    usage = {
        "input_tokens": 10,
        "output_tokens": 1,
        "cache_read_input_tokens": 7,
        "cache_creation_input_tokens": 3,
    }
    message = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": DEFAULT_MODEL,
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": usage,
    }
    events = [
        ("message_start", {"message": message}),
        ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"index": 0}),
        (
            "message_delta",
            {
                "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                "usage": {"output_tokens": 42},
            },
        ),
        ("message_stop", {}),
    ]
    return "".join(
        f"event: {n}\ndata: {json.dumps({'type': n} | d)}\n\n" for n, d in events
    ).encode()


def provider(handler, **kw) -> AnthropicProvider:
    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    return AnthropicProvider(KEY, http_client=client, max_retries=0, **kw)


def ok(stop_reason: str = "end_turn"):
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            content=sse(stop_reason),
            headers={"content-type": "text/event-stream", "request-id": "req_1"},
        )

    return handler


def test_a_complete_answer_with_usage_and_raw() -> None:
    r = provider(ok()).complete(REQUEST)
    assert r.text == '{"a": 1}' and r.stop_reason == "end" and r.model == DEFAULT_MODEL
    assert r.usage == Usage(10, 42, 7, 3)
    assert r.request_id == "req_1"
    assert json.loads(json.dumps(r.raw))["id"] == "msg_1"


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
def test_truncated_and_refused_answers_are_reported_as_such(stop: str) -> None:
    assert provider(ok(stop)).complete(REQUEST).stop_reason == stop


def test_request_goes_only_to_anthropic_with_schema_effort_and_no_fallback(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "someone-elses-login")
    seen = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"], seen["headers"] = str(request.url), request.headers
        seen["body"] = json.loads(request.content)
        return ok()(request)

    provider(handler).complete(REQUEST)
    assert seen["url"].startswith(ENDPOINT + "/")
    assert seen["headers"]["authorization"] == f"Bearer {KEY}"  # SDK 2.x; not the login
    body = seen["body"]
    assert body["output_config"]["effort"] == "medium"
    assert body["output_config"]["format"]["schema"] == {"type": "object"}
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "fallbacks" not in body and "tools" not in body and "temperature" not in body


@pytest.mark.parametrize(
    ("status", "message", "kind", "fatal", "retryable"),
    [
        (401, "invalid x-api-key", "auth", True, False),
        (403, "no", "permission", True, False),
        (404, "model", "not_found", True, False),
        (400, "Your credit balance is too low", "credit", True, False),
        (400, "bad", "bad_request", False, False),
        (413, "large", "too_large", False, False),
        (429, "slow down", "rate_limit", False, True),
        (500, "oops", "server", False, True),
        (529, "overloaded", "server", False, True),
    ],
)
def test_http_errors_are_classified(status, message, kind, fatal, retryable) -> None:
    body = {"type": "error", "error": {"type": "some_error", "message": message}}
    p = provider(lambda r: httpx2.Response(status, json=body))
    with pytest.raises(ProviderError) as e:
        p.complete(REQUEST)
    assert (e.value.kind, e.value.fatal, e.value.retryable) == (kind, fatal, retryable)


def test_network_and_timeout_errors() -> None:
    def no_network(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route")

    def slow(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow")

    for handler, kind in ((no_network, "network"), (slow, "timeout")):
        with pytest.raises(ProviderError) as e:
            provider(handler).complete(REQUEST)
        assert e.value.kind == kind and e.value.retryable


def test_error_messages_contain_neither_the_key_nor_the_text() -> None:
    body = {"type": "error", "error": {"type": "invalid", "message": f"{KEY} user text"}}
    with pytest.raises(ProviderError) as e:
        provider(lambda r: httpx2.Response(400, json=body)).complete(REQUEST)
    assert KEY not in str(e.value) and "user text" not in str(e.value)


def test_description_and_missing_key() -> None:
    assert KEY not in json.dumps(provider(ok()).describe())
    with pytest.raises(ProviderError) as e:
        AnthropicProvider("  ")
    assert e.value.kind == "setup" and e.value.fatal


def test_cost_uses_every_token_kind_and_is_unknown_for_unlisted_models() -> None:
    p = provider(ok())
    million = Usage(1_000_000, 1_000_000, 1_000_000, 1_000_000)
    for model in MODELS:
        assert p.cost_usd(model, million) == pytest.approx(sum(PRICES[model]))
    assert p.cost_usd("another-model", million) is None
    assert Usage(1, 2, 3, 4) + Usage(1, 1, 1, 1) == Usage(2, 3, 4, 5)
