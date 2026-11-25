"""Which labels a person should look at first (ADR 0014).

Rules, not the model's opinion of itself, come first: self-reported confidence misses
confident mistakes. Reasons are hints; they change no label and exclude nothing.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from historia.skills.classify.schema import LabelSet

RISKY, CONTRADICTION, DOUBT = 1, 2, 3


@dataclass(frozen=True)
class Reason:
    rank: int  # RISKY first
    text: str


def reasons(sets: Iterable[LabelSet], role: str = "unknown") -> list[Reason]:
    """Why these labels deserve a look. ``role`` is the speaker's: gm, player, unknown."""
    out: list[Reason] = []
    for s in sets:
        if s.asserts_event and s.garbled:
            out.append(Reason(RISKY, "an event read from misheard text"))
        if s.asserts_event and s.confidence == "low":
            out.append(Reason(RISKY, "an event the model is unsure of"))
        if s.fiction == "narrated" and role == "player":
            out.append(Reason(CONTRADICTION, "narrated as fact by a player"))
        if s.fiction not in ("none", "unclear") and "fiction" not in s.topic:
            out.append(Reason(CONTRADICTION, "fictional status without the fiction topic"))
        if s.mode == "out_of_character" and s.fiction == "declared":
            out.append(Reason(CONTRADICTION, "an action declared out of character"))
        if s.sincerity in ("joke", "sarcasm") and s.fiction in ("declared", "narrated"):
            out.append(Reason(CONTRADICTION, "a joke labelled as an event"))
        if s.confidence == "low" and not s.asserts_event:
            out.append(Reason(DOUBT, "the model is unsure"))
        if s.unanchored:
            out.append(Reason(DOUBT, "which part of the line this covers is unknown"))
    unique = {(r.rank, r.text): r for r in out}
    return sorted(unique.values(), key=lambda r: r.rank)
