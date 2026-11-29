"""Guards against: transcript text sent off the computer, through a proxy or to a remote
host, and truncated or refused local answers accepted."""

import json

import pytest

from historia.skills.local_provider import LocalProvider, check_local, open_local_model
from historia.skills.provider import ModelRequest, ProviderError, Usage
from tests.support.fake_local_server import FakeLocalServer

REQUEST = ModelRequest("system text", "user text", {"type": "object"}, "fake-local", "high", 9)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com:8080",
        "http://192.168.1.10:8080",
        "http://127.0.0.1.evil.example:8080",
        "file:///C:/x",
        "ftp://localhost/",
        "localhost:8080",
    ],
)
def test_only_a_server_on_this_computer_is_accepted(url: str) -> None:
    with pytest.raises(ProviderError) as e:
        LocalProvider(url)
    assert e.value.kind == "setup" and e.value.fatal


def test_loopback_addresses_are_accepted() -> None:
    for url in ("http://127.0.0.1:8080/", "http://localhost:1", "http://[::1]:8080"):
        assert check_local(url) == url.rstrip("/")


def test_a_complete_answer_and_the_request_sent(monkeypatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")  # a proxy that would fail
    monkeypatch.setenv("NO_PROXY", "")
    with FakeLocalServer() as server:
        provider = LocalProvider(server.url)
        r = provider.complete(REQUEST)
        (body,) = server.requests
    assert json.loads(r.text)["lines"] == []  # the fake answers from the prompt's targets
    assert r.stop_reason == "end" and r.model == "fake-local"
    assert r.usage == Usage(100, 50) and r.request_id == "chatcmpl-1"
    assert r.raw["timings"]["predicted_per_second"] == 42.0 and r.raw["elapsed_s"] >= 0
    assert body["messages"] == [
        {"role": "system", "content": "system text"},
        {"role": "user", "content": "user text"},
    ]
    assert body["response_format"]["json_schema"]["schema"] == {"type": "object"}
    assert body["temperature"] == 0 and body["max_tokens"] == 9
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert provider.cost_usd("fake-local", r.usage) == 0.0
    assert provider.off_machine is False
    assert provider.exact_schema is True and r.raw["request_temperature"] == 0


def test_a_retry_is_not_the_same_request() -> None:
    """At temperature 0 a second identical request returns the identical answer."""
    from dataclasses import replace

    with FakeLocalServer() as server:
        r = LocalProvider(server.url).complete(replace(REQUEST, attempt=2))
        (body,) = server.requests
    assert body["temperature"] > 0 and r.raw["request_temperature"] == body["temperature"]


@pytest.mark.parametrize(("finish", "stop"), [("length", "max_tokens"), ("weird", "weird")])
def test_truncated_answers_are_reported(finish: str, stop: str) -> None:
    with FakeLocalServer(reply=lambda body: (200, finish, "{")) as server:
        assert LocalProvider(server.url).complete(REQUEST).stop_reason == stop


@pytest.mark.parametrize(
    ("status", "kind"), [(400, "bad_request"), (500, "server"), (503, "server"), (418, "other")]
)
def test_http_errors_are_classified(status: int, kind: str) -> None:
    with (
        FakeLocalServer(reply=lambda body: (status, "", "")) as server,
        pytest.raises(ProviderError) as e,
    ):
        LocalProvider(server.url).complete(REQUEST)
    assert e.value.kind == kind and "user text" not in str(e.value)


def test_no_server_is_a_retryable_network_error() -> None:
    with FakeLocalServer() as server:
        url = server.url
    with pytest.raises(ProviderError) as e:
        LocalProvider(url, timeout_s=2).complete(REQUEST)
    assert e.value.kind == "network" and e.value.retryable


def test_description_names_the_model_and_context() -> None:
    with FakeLocalServer("my-model-Q4") as server:
        d = LocalProvider(server.url, runtime={"model_file": "my-model-Q4.gguf"}).describe()
        assert LocalProvider(server.url).first_model() == "my-model-Q4"
    assert d["provider"] == "local" and d["runtime"]["model_file"] == "my-model-Q4.gguf"
    assert d["server"]["n_ctx"] == 32768 and d["server"]["models"] == ["my-model-Q4"]


def test_open_local_model_needs_a_server_or_a_model_file(tmp_path) -> None:
    with (
        pytest.raises(ProviderError, match="choose a model file"),
        open_local_model(model_file=None, server_exe=None, server_url=""),
    ):
        pass
    with FakeLocalServer("served") as server:
        with open_local_model(server_url=server.url) as (provider, model):
            assert model == "served" and provider.url == server.url
        with open_local_model(server_url=server.url, model="other") as (_, model):
            assert model == "other"
    with (
        pytest.raises(ProviderError, match="model file was not found"),
        open_local_model(model_file=tmp_path / "none.gguf", server_exe=__file__),
    ):
        pass
