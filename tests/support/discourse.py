"""Builders for discourse-classification tests. All text is invented."""

from __future__ import annotations

import json
from typing import Any

from historia.core.models import NS_PER_S
from historia.skills.classify.windows import SourceLine, Window, plan_windows


def line(i: int, text: str = "bonjour", who: str = "p1", gap_s: float = 0.5, **kw: Any):
    """Line ``i`` of a session: 1 s of speech every 1 + gap seconds."""
    start = int(i * (1 + gap_s) * NS_PER_S)
    return SourceLine(f"L{i}", who, start, start + NS_PER_S, text, **kw)


def window_of(*texts: str, who: str = "p1") -> Window:
    """One window whose lines are all targets."""
    return plan_windows([line(i, t, who) for i, t in enumerate(texts)])[0]


def label(n: Any, **kw: Any) -> dict[str, Any]:
    base = {
        "n": n,
        "ex": 1,
        "topic": ["fiction"],
        "mode": "out_of_character",
        "act": "assert",
        "sincerity": "sincere",
        "fiction": "none",
        "garbled": False,
        "confidence": "high",
        "because": [],
        "quote": None,
        "note": None,
    }
    return base | kw


def answer(*labels: dict[str, Any], exchanges: list[dict[str, Any]] | None = None) -> str:
    if exchanges is None:
        exchanges = [{"ex": 1, "what": "Ils parlent.", "outcome": "none", "doubt": None}]
    return json.dumps({"exchanges": exchanges, "lines": list(labels)}, ensure_ascii=False)


def answer_for(window: Window, **kw: Any) -> str:
    """A valid answer giving every target line the same labels."""
    numbers = [n for n, r in window.numbered().items() if r.id in window.target_ids]
    return answer(*(label(n, **kw) for n in numbers))
