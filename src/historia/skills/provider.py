"""The model-provider port (ADR 0015): one request, one response, one error type.

Provider-neutral. An adapter owns its SDK, its key, its retries and its prices; the
caller owns prompts, validation, storage and what a failure means.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ModelRequest:
    system: str  # stable across a run, so a provider may cache it
    user: str
    schema: dict[str, Any]  # JSON schema the answer must follow
    model: str
    effort: str = "medium"
    max_output_tokens: int = 32_000
    attempt: int = 1  # a repeated request; a deterministic provider should vary it


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0  # not served from or written to a cache
    output_tokens: int = 0  # thinking included
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
        )

    def to_dict(self) -> dict[str, int]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> Usage:
        known = {k: int(v or 0) for k, v in (d or {}).items() if k in cls.__dataclass_fields__}
        return cls(**known)


@dataclass(frozen=True)
class ModelResponse:
    text: str
    stop_reason: str  # "end", "max_tokens", "refusal", or the provider's own word
    model: str  # what actually answered
    usage: Usage
    request_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)  # the provider's answer, complete


class ProviderError(Exception):
    """A call that produced no answer.

    ``kind``: auth, permission, credit, not_found, bad_request, too_large, rate_limit,
    server, timeout, network, setup, other. ``fatal`` means every other call of the run
    would fail the same way. The message never contains a key or transcript text."""

    FATAL = frozenset({"auth", "permission", "credit", "not_found", "setup"})
    RETRYABLE = frozenset({"rate_limit", "server", "timeout", "network"})

    def __init__(self, kind: str, message: str, request_id: str | None = None):
        super().__init__(message)
        self.kind = kind
        self.request_id = request_id

    @property
    def fatal(self) -> bool:
        return self.kind in self.FATAL

    @property
    def retryable(self) -> bool:
        return self.kind in self.RETRYABLE


class ModelProvider(Protocol):
    name: str
    #: True if text goes off this computer (a cloud API): then the people whose words
    #: are sent must have agreed (ADR 0015). A provider that does not say counts as True.
    off_machine: bool
    #: True if the provider enforces the whole JSON schema while generating (enums of
    #: integers, ``minItems``): then each window gets a schema naming its target lines.
    #: A provider that does not say counts as False.
    exact_schema: bool

    def describe(self) -> dict[str, Any]:
        """Provider, SDK version, endpoint: recorded with every run. No secrets."""
        ...

    def complete(self, request: ModelRequest) -> ModelResponse:
        """One call. Raises ``ProviderError``. May be called from several threads."""
        ...

    def cost_usd(self, model: str, usage: Usage) -> float | None:
        """Cost at the adapter's recorded prices; None if the model is not listed."""
        ...
