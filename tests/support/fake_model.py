"""A model provider that answers from the prompt itself: no network, no key, no cost."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from typing import Any

from historia.skills.provider import ModelRequest, ModelResponse, ProviderError, Usage
from tests.support.discourse import answer, label

TARGET_RE = re.compile(r"^>\s+(\d+) \| \S+ \| (\S+)(?: ~)? \| (.*)$", re.M)
FAKE_PRICE = 0.01  # USD per call, for cost tests

#: text fragment -> labels, so scripted lines get recognisable labels
RULES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("blague", {"sincerity": "joke"}),
    ("je frappe", {"mode": "narration", "act": "declare_action", "fiction": "declared"}),
    ("la porte", {"mode": "narration", "act": "describe", "fiction": "narrated"}),
    ("peut-être", {"confidence": "low", "note": "ou bien une question"}),
)


def targets(request: ModelRequest) -> list[tuple[int, str, str]]:
    """``(number, speaker tag, text)`` of the prompt's target lines."""
    return [(int(n), who, text) for n, who, text in TARGET_RE.findall(request.user)]


def good_answer(request: ModelRequest) -> str:
    labels = []
    for n, _who, text in targets(request):
        extra: dict[str, Any] = {}
        for fragment, values in RULES:
            if fragment in text:
                extra |= values
        labels.append(label(n, **extra))
    return answer(*labels)


class FakeModel:
    name = "anthropic"  # the provider people agreed to in tests
    off_machine = True

    def __init__(self, reply: Callable[[ModelRequest, int], str | ProviderError] | None = None):
        self.reply = reply
        self.requests: list[ModelRequest] = []
        self.stop_reason = "end"
        self.answers_as: str | None = None
        self._lock = threading.Lock()

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name, "endpoint": "fake", "sdk": "fake 1"}

    def complete(self, request: ModelRequest) -> ModelResponse:
        with self._lock:
            self.requests.append(request)
            n = len(self.requests)
        out = self.reply(request, n) if self.reply else good_answer(request)
        if isinstance(out, ProviderError):
            raise out
        return ModelResponse(
            text=out,
            stop_reason=self.stop_reason,
            model=self.answers_as or request.model,
            usage=Usage(100, 50, 10, 5),
            request_id=f"req_{n}",
            raw={"id": f"msg_{n}", "content": json.loads(json.dumps([out]))},
        )

    def cost_usd(self, model: str, usage: Usage) -> float | None:
        if model == "unpriced":
            return None
        return FAKE_PRICE * (usage.input_tokens / 100)
