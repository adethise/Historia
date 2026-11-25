"""Label values and the output schema (ADR 0014).

Values name the kind of discourse, not its truth. Whether something happened in the
campaign is decided in Phase 4 from these labels and the source lines.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from historia.storage.journal import dumps

SCHEMA_VERSION = 1

TOPICS = ("fiction", "rules", "table", "off_topic", "unclear")
MODES = ("in_character", "out_of_character", "narration", "unclear")
ACTS = (
    "declare_action",
    "propose",
    "agree",
    "decline",
    "question",
    "assert",
    "describe",
    "instruct",
    "interjection",
    "other",
    "unclear",
)
SINCERITY = ("sincere", "joke", "sarcasm", "unclear")
FICTION = (
    "narrated",
    "declared",
    "intended",
    "hypothetical",
    "abandoned",
    "claimed",
    "speculated",
    "recalled",
    "none",
    "unclear",
)
CONFIDENCE = ("high", "low")
OUTCOMES = ("settled", "open", "none", "unclear")

#: The single-valued dimensions a label set carries, and their values.
DIMENSIONS: dict[str, tuple[str, ...]] = {
    "mode": MODES,
    "act": ACTS,
    "sincerity": SINCERITY,
    "fiction": FICTION,
    "confidence": CONFIDENCE,
}

MAX_BECAUSE = 5


@dataclass(frozen=True)
class LabelSet:
    """One reading of a line, or of a part of it. ``span`` is a half-open character
    range in the line's text as classified; None means the whole line, or a part that
    could not be located (then ``unanchored`` is True)."""

    topic: tuple[str, ...]
    mode: str
    act: str
    sincerity: str
    fiction: str
    confidence: str = "high"
    garbled: bool = False
    because: tuple[str, ...] = ()  # line ids
    note: str | None = None
    span: tuple[int, int] | None = None
    quote: str | None = None
    unanchored: bool = False

    @property
    def asserts_event(self) -> bool:
        """The label says something is happening in the fiction. A line wrongly put
        here is the dangerous error (ADR 0014)."""
        return self.fiction in ("narrated", "declared") and self.sincerity not in (
            "joke",
            "sarcasm",
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic": list(self.topic),
            "mode": self.mode,
            "act": self.act,
            "sincerity": self.sincerity,
            "fiction": self.fiction,
            "confidence": self.confidence,
            "garbled": self.garbled,
            "because": list(self.because),
            "note": self.note,
            "span": list(self.span) if self.span else None,
            "quote": self.quote,
            "unanchored": self.unanchored,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LabelSet:
        problems = check_label_values(d)
        if problems:
            raise ValueError("; ".join(problems))
        span = d.get("span")
        return cls(
            topic=tuple(d["topic"]),
            mode=d["mode"],
            act=d["act"],
            sincerity=d["sincerity"],
            fiction=d["fiction"],
            confidence=d.get("confidence", "high"),
            garbled=bool(d.get("garbled", False)),
            because=tuple(d.get("because") or ()),
            note=d.get("note"),
            span=(span[0], span[1]) if span else None,
            quote=d.get("quote"),
            unanchored=bool(d.get("unanchored", False)),
        )


def check_label_values(d: dict[str, Any]) -> list[str]:
    """Problems with a label set's values (empty if none)."""
    problems = []
    topic = d.get("topic")
    if not isinstance(topic, (list, tuple)) or not topic:
        problems.append("topic must list at least one value")
    else:
        bad = [t for t in topic if t not in TOPICS]
        if bad:
            problems.append(f"unknown topic {bad}")
    for name, values in DIMENSIONS.items():
        value = d.get(name, "high" if name == "confidence" else None)
        if value not in values:
            problems.append(f"unknown {name} {value!r}")
    return problems


def output_schema() -> dict[str, Any]:
    """The JSON schema sent to the provider.

    Every property is required, because providers keep the declared order only for
    required ones, and exchanges must come before the lines that refer to them."""

    def enum(values: tuple[str, ...]) -> dict[str, Any]:
        return {"type": "string", "enum": list(values)}

    def obj(**properties: Any) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }

    nullable = {"type": ["string", "null"]}
    exchange = obj(
        ex={"type": "integer"},
        what={"type": "string"},
        outcome=enum(OUTCOMES),
        doubt=nullable,
    )
    line = obj(
        n={"type": "integer"},
        ex={"type": "integer"},
        topic={"type": "array", "items": enum(TOPICS)},
        mode=enum(MODES),
        act=enum(ACTS),
        sincerity=enum(SINCERITY),
        fiction=enum(FICTION),
        garbled={"type": "boolean"},
        confidence=enum(CONFIDENCE),
        because={"type": "array", "items": {"type": "integer"}},
        quote=nullable,
        note=nullable,
    )
    return obj(
        exchanges={"type": "array", "items": exchange},
        lines={"type": "array", "items": line},
    )


def schema_sha256() -> str:
    return hashlib.sha256(dumps(output_schema()).encode()).hexdigest()
