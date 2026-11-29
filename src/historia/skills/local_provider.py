"""Local model adapter for the model-provider port (ADR 0016).

Speaks the OpenAI-compatible Chat Completions API that llama.cpp's ``llama-server``,
LM Studio and Ollama all serve, so any model they can load can be used. Transcript text
never leaves the computer:

- only a server on this computer is accepted (``localhost``, ``127.0.0.1``, ``::1``);
- system proxy settings are ignored, so no proxy ever sees the text;
- nothing is billed: cost is zero.

The answer is constrained by the JSON schema (``response_format``); the caller still
validates it. Thinking is switched off where the chat template allows it: the schema
constrains the whole answer, and a model's visible reasoning would break it.
"""

from __future__ import annotations

import contextlib
import json
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from historia.skills.provider import ModelRequest, ModelResponse, ProviderError, Usage

RETRY_TEMPERATURE = 0.4
DEFAULT_URL = "http://127.0.0.1:8080"
LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
TIMEOUT_S = 1800.0  # one window can take minutes on a large model
_STOP = {"stop": "end", "length": "max_tokens", "content_filter": "refusal"}


def check_local(url: str) -> str:
    """``url`` without a trailing slash, if it is a server on this computer."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or parts.hostname not in LOOPBACK:
        raise ProviderError(
            "setup",
            "only a model server on this computer can be used (localhost or 127.0.0.1): "
            "transcript text must not leave it",
        )
    return url.strip().rstrip("/")


class LocalProvider:
    name = "local"
    off_machine = False
    exact_schema = True  # llama.cpp turns the schema into a grammar

    def __init__(
        self,
        url: str = DEFAULT_URL,
        *,
        timeout_s: float = TIMEOUT_S,
        runtime: dict[str, Any] | None = None,
    ) -> None:
        self.url = check_local(url)
        self.timeout_s = timeout_s
        self.runtime = runtime or {}  # how the server was started, for provenance
        # An empty ProxyHandler: HTTP(S)_PROXY variables are not honoured.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # -- HTTP -----------------------------------------------------------------------------

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(  # noqa: S310 - check_local allows http(s) only
            self.url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with self._opener.open(request, timeout=self.timeout_s) as response:  # noqa: S310
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            kind = {400: "bad_request", 404: "not_found", 413: "too_large"}.get(e.code)
            kind = kind or ("server" if e.code >= 500 else "other")
            raise ProviderError(kind, f"the local model server refused (HTTP {e.code})") from e
        except TimeoutError as e:
            raise ProviderError("timeout", "the local model server did not answer in time") from e
        except (urllib.error.URLError, ConnectionError) as e:
            raise ProviderError("network", f"no local model server answers at {self.url}") from e
        except ValueError as e:
            raise ProviderError("other", "the local model server sent an unreadable answer") from e

    def server_info(self) -> dict[str, Any]:
        """What the server says it runs: model, context size, build (llama.cpp ``/props``;
        other servers: ``/v1/models``). Never raises."""
        info: dict[str, Any] = {}
        for path in ("/props", "/v1/models"):
            try:
                answer = self._call("GET", path)
            except ProviderError:
                continue
            if path == "/props" and isinstance(answer, dict):
                settings = answer.get("default_generation_settings") or {}
                info["model_path"] = answer.get("model_path")
                info["n_ctx"] = settings.get("n_ctx") or answer.get("n_ctx")
                info["build"] = answer.get("build_info")
            elif isinstance(answer, dict):
                info["models"] = [m.get("id") for m in answer.get("data", [])][:5]
        return info

    # -- the port -------------------------------------------------------------------------

    def describe(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "endpoint": self.url,
            "runtime": self.runtime,
            "server": self.server_info(),
        }

    def first_model(self) -> str | None:
        """The model a running server offers first (``/v1/models``)."""
        try:
            answer = self._call("GET", "/v1/models")
            return answer["data"][0]["id"]
        except (ProviderError, KeyError, IndexError, TypeError):
            return None

    def complete(self, request: ModelRequest) -> ModelResponse:
        body = {
            "model": request.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            "max_tokens": request.max_output_tokens,
            # temperature 0 repeats an answer exactly, so a retry must differ
            "temperature": 0 if request.attempt <= 1 else RETRY_TEMPERATURE,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "labels", "strict": True, "schema": request.schema},
            },
            "chat_template_kwargs": {"enable_thinking": False},
            "cache_prompt": True,  # llama.cpp: reuse the shared system prompt
        }
        started = time.monotonic()
        answer = self._call("POST", "/v1/chat/completions", body)
        try:
            choice = answer["choices"][0]
            text = choice["message"].get("content") or ""
            finish = choice.get("finish_reason") or "none"
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise ProviderError("other", "the local model server sent no answer") from e
        usage = answer.get("usage") or {}
        raw = dict(answer)
        raw["elapsed_s"] = round(time.monotonic() - started, 3)
        raw["request_temperature"] = body["temperature"]
        return ModelResponse(
            text=text,
            stop_reason=_STOP.get(finish, finish),
            model=answer.get("model") or request.model,
            usage=Usage(
                input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
            ),
            request_id=answer.get("id"),
            raw=raw,
        )

    def cost_usd(self, model: str, usage: Usage) -> float | None:
        return 0.0


@contextlib.contextmanager
def open_local_model(
    *,
    model_file: str | Path | None = None,
    server_exe: str | Path | None = None,
    server_url: str | None = None,
    model: str | None = None,
    context: int | None = None,
    log_dir: Path | None = None,
) -> Iterator[tuple[LocalProvider, str]]:
    """``(provider, model name)``: either a server already running on this computer
    (``server_url``), or llama-server started for the duration of the ``with`` block."""
    from historia.skills.llama_server import DEFAULT_CONTEXT, LlamaServer, ServerConfig

    if server_url:
        provider = LocalProvider(server_url, runtime={"runtime": "external server"})
        name = model or provider.first_model()
        if not name:
            raise ProviderError("setup", f"no model is loaded by the server at {provider.url}")
        yield provider, name
        return
    if not model_file or not server_exe:
        raise ProviderError(
            "setup",
            "choose a model file (.gguf) and llama-server.exe, or the address of a model "
            "server already running on this computer",
        )
    config = ServerConfig(
        exe=Path(server_exe),
        model=Path(model_file),
        context=context or DEFAULT_CONTEXT,
        log_file=(log_dir / "llama-server.log") if log_dir else None,
    )
    with LlamaServer(config) as server:
        yield LocalProvider(server.url, runtime=config.describe()), config.alias
