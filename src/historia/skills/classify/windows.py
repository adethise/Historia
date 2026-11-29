"""The partition of a session into classification windows (ADR 0014).

Target lines of all windows partition the session's lines: each line is a target
exactly once. Context lines around a window are read-only. Pure and deterministic.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SourceLine:
    """One effective transcript line as the skill sees it.

    A withheld line (its speaker did not agree to send text) carries no text: it only
    marks that someone spoke."""

    id: str
    participant_id: str
    start_ns: int
    end_ns: int
    text: str
    overlaps: bool = False
    unclear: bool = False
    withheld: bool = False

    def __post_init__(self) -> None:
        if self.withheld and self.text:
            raise ValueError("a withheld line must not carry its text")


@dataclass(frozen=True)
class WindowParams:
    min_lines: int = 60
    max_lines: int = 100
    context_lines: int = 25
    min_tail: int = 20  # a last window shorter than this is avoided

    def __post_init__(self) -> None:
        if not 1 <= self.min_lines <= self.max_lines or self.context_lines < 0:
            raise ValueError("window sizes must satisfy 1 <= min <= max and context >= 0")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Window:
    index: int  # 1-based
    rows: tuple[SourceLine, ...]  # context and targets, in time order, withheld included
    target_ids: frozenset[str]

    def numbered(self) -> dict[int, SourceLine]:
        """Local numbers used in the prompt. Withheld lines have none."""
        visible = [r for r in self.rows if not r.withheld]
        return dict(enumerate(visible, 1))

    def target_numbers(self) -> list[int]:
        """The prompt numbers of the target lines, in order."""
        return [n for n, r in self.numbered().items() if r.id in self.target_ids]

    @property
    def targets(self) -> list[SourceLine]:
        return [r for r in self.rows if r.id in self.target_ids]

    @property
    def context(self) -> list[SourceLine]:
        return [r for r in self.rows if r.id not in self.target_ids and not r.withheld]

    @property
    def name(self) -> str:
        return f"w{self.index:03d}"


def _silence_before(rows: Sequence[SourceLine]) -> list[int]:
    """Nanoseconds without any speech just before each row (all speakers)."""
    out: list[int] = []
    end: int | None = None
    for r in rows:
        out.append(0 if end is None else max(0, r.start_ns - end))
        end = r.end_ns if end is None else max(end, r.end_ns)
    return out


def plan_windows(lines: Sequence[SourceLine], params: WindowParams | None = None) -> list[Window]:
    """Windows over ``lines`` (any order in, time order out)."""
    params = params or WindowParams()
    rows = sorted(lines, key=lambda x: (x.start_ns, x.end_ns, x.participant_id, x.id))
    if len({r.id for r in rows}) != len(rows):
        raise ValueError("line ids must be unique")
    silence = _silence_before(rows)
    targets = [i for i, r in enumerate(rows) if not r.withheld]  # indexes into rows
    windows: list[Window] = []
    at = 0
    while at < len(targets):
        left = len(targets) - at
        if left <= params.max_lines:
            size = left
        else:
            hi = params.max_lines
            if left - hi < params.min_tail:
                hi = max(params.min_lines, left - params.min_tail)
            # the longest silence wins; the earliest one among equals
            size = max(
                range(params.min_lines, hi + 1),
                key=lambda k: (silence[targets[at + k]], -k),
            )
        chosen = targets[at : at + size]
        first = max(0, chosen[0] - params.context_lines)
        last = min(len(rows), chosen[-1] + 1 + params.context_lines)
        windows.append(
            Window(
                index=len(windows) + 1,
                rows=tuple(rows[first:last]),
                target_ids=frozenset(rows[i].id for i in chosen),
            )
        )
        at += size
    return windows
