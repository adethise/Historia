"""A stand-in for llama-server: the OpenAI-compatible endpoints Historia uses.

In a test thread (``FakeLocalServer``) or as a process that takes llama-server's
arguments (``python -m tests.support.fake_local_server --port N --alias A ...``).
Answers come from the prompt itself (``tests.support.fake_model.good_answer``).
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from historia.skills.provider import ModelRequest  # noqa: E402
from tests.support.fake_model import good_answer  # noqa: E402

#: request body -> (HTTP status, finish reason, content)
Reply = Callable[[dict[str, Any]], tuple[int, str, str]]


def default_reply(body: dict[str, Any]) -> tuple[int, str, str]:
    system, user = (m["content"] for m in body["messages"])
    request = ModelRequest(system, user, {}, body.get("model", ""))
    return 200, "stop", good_answer(request)


class FakeLocalServer:
    def __init__(self, alias: str = "fake-local", reply: Reply | None = None):
        self.alias = alias
        self.reply = reply or default_reply
        self.requests: list[dict[str, Any]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # keep test output clean
                pass

            def _send(self, status: int, obj: Any) -> None:
                data = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802 - http.server API
                if self.path == "/health":
                    self._send(200, {"status": "ok"})
                elif self.path == "/props":
                    self._send(
                        200,
                        {
                            "model_path": f"C:/models/{outer.alias}.gguf",
                            "default_generation_settings": {"n_ctx": 32768},
                            "build_info": "fake-1",
                        },
                    )
                elif self.path == "/v1/models":
                    self._send(200, {"data": [{"id": outer.alias}]})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802 - http.server API
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                status, finish, content = outer.reply(body)
                if status != 200:
                    self._send(status, {"error": {"message": "refused"}})
                    return
                self._send(
                    200,
                    {
                        "id": f"chatcmpl-{len(outer.requests)}",
                        "model": outer.alias,
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": finish,
                                "message": {"role": "assistant", "content": content},
                            }
                        ],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                        "timings": {"predicted_per_second": 42.0},
                    },
                )

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self) -> FakeLocalServer:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def main() -> None:
    """Behave like ``llama-server``: parse its arguments, serve until killed."""
    p = argparse.ArgumentParser()
    p.add_argument("--model")
    p.add_argument("--alias", default="fake-local")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument("--fail", action="store_true", help="exit at once, as on a load failure")
    args, _unknown = p.parse_known_args()
    if args.fail:
        sys.exit(7)
    server = FakeLocalServer(args.alias)
    server.httpd.server_close()
    server.httpd = ThreadingHTTPServer(("127.0.0.1", args.port), server.httpd.RequestHandlerClass)
    print(f"fake llama-server for {args.model} on {args.port}", flush=True)
    server.httpd.serve_forever()


if __name__ == "__main__":
    main()
