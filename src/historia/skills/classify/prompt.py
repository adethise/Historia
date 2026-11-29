"""Rendering: the versioned prompt, the people at the table, names, and one window.

What leaves the machine is exactly what this module writes: transcript text of people
who agreed, character names, glossary spellings, times. Never participant display
names, Discord IDs, or internal IDs.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources

from historia.core.models import NS_PER_S
from historia.skills.classify.windows import Window

SILENCE_SHOWN_NS = 5 * NS_PER_S
WITHHELD = "--- speech withheld ---"


def prompt_text() -> str:
    return (resources.files(__package__) / "prompt.md").read_text(encoding="utf-8")


def prompt_sha256() -> str:
    return hashlib.sha256(prompt_text().encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Seat:
    """A person at the table as the model sees them."""

    participant_id: str
    role: str = "unknown"  # gm, player, unknown
    characters: tuple[str, ...] = ()


@dataclass(frozen=True)
class GlossaryTerm:
    canonical: str
    heard_as: tuple[str, ...] = ()


def speaker_tags(seats: Sequence[Seat]) -> dict[str, str]:
    """participant id -> tag (GM, GM2, P1, S1…), stable for one run."""
    counts: dict[str, int] = {}
    tags = {}
    for seat in seats:
        prefix = {"gm": "GM", "player": "P"}.get(seat.role, "S")
        counts[prefix] = n = counts.get(prefix, 0) + 1
        tags[seat.participant_id] = "GM" if prefix == "GM" and n == 1 else f"{prefix}{n}"
    return tags


def render_system(seats: Sequence[Seat], glossary: Sequence[GlossaryTerm]) -> str:
    tags = speaker_tags(seats)
    parts = [prompt_text().rstrip(), "", "# The table", ""]
    for seat in seats:
        role = {"gm": "game master", "player": "player"}.get(seat.role, "role not known")
        plays = f", plays {', '.join(seat.characters)}" if seat.characters else ""
        parts.append(f"- {tags[seat.participant_id]}: {role}{plays}")
    if not any(s.role == "gm" for s in seats):
        parts.append("")
        parts.append(
            "Nobody is marked as game master: infer it from the lines, and lower your "
            "confidence where it matters."
        )
    if glossary:
        parts += ["", "# Names in this campaign (and how they are sometimes misheard)", ""]
        for g in glossary:
            heard = f" (heard as: {', '.join(g.heard_as)})" if g.heard_as else ""
            parts.append(f"- {g.canonical}{heard}")
    return "\n".join(parts) + "\n"


def clock(ns: int) -> str:
    s = max(0, ns) // NS_PER_S
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def render_window(window: Window, seats: Sequence[Seat], recording_start_ns: int = 0) -> str:
    tags = speaker_tags(seats)
    number = {r.id: n for n, r in window.numbered().items()}
    out: list[str] = []
    end: int | None = None
    for r in window.rows:
        if end is not None and r.start_ns - end > SILENCE_SHOWN_NS:
            out.append(f"--- {(r.start_ns - end) // NS_PER_S} s without speech ---")
        end = r.end_ns if end is None else max(end, r.end_ns)
        if r.withheld:
            if not out or out[-1] != WITHHELD:
                out.append(WITHHELD)
            continue
        mark = ">" if r.id in window.target_ids else " "
        overlap = " ~" if r.overlaps else ""
        unclear = " (unclear)" if r.unclear else ""
        text = " ".join(r.text.split())
        out.append(
            f"{mark} {number[r.id]:>3} | {clock(r.start_ns - recording_start_ns)} | "
            f"{tags[r.participant_id]}{overlap} | {text}{unclear}"
        )
    numbers = window.target_numbers()
    span = f", lines {numbers[0]} to {numbers[-1]}" if numbers else ""
    return (
        "<transcript>\n" + "\n".join(out) + "\n</transcript>\n\n"
        f"Label the {len(numbers)} target line(s) marked with >{span}. "
        "Do not label the other lines."
    )
