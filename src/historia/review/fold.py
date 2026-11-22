"""Effective transcript = fold(frozen base lines, correction events in ``seq`` order).

Pure and deterministic: no I/O. Revision *n* is the fold of the events with
``seq <= n``, so any earlier effective transcript can be rebuilt (ADR 0009).

An event applies only if every value in its ``before`` matches the value in
effect. Otherwise it is skipped and reported as a conflict, never guessed.

Event kinds and the line fields they change:

==========  =============================================
text        text
speaker     participant_id  (the source track never changes)
bounds      start_offset_ns, end_offset_ns
exclude     excluded   (None, or a reason category)
unclear     unclear    (None, or a note; "" is a note-less mark)
reviewed    reviewed   (bool)
split       one line into two children at ``after.at_ns``; the parent is hidden
unsplit     undo a split whose children were not corrected since
dismiss     a suggestion key, so it is not offered again
undismiss   undo a dismissal
==========  =============================================
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

KIND_FIELDS: dict[str, tuple[str, ...]] = {
    "text": ("text",),
    "speaker": ("participant_id",),
    "bounds": ("start_offset_ns", "end_offset_ns"),
    "exclude": ("excluded",),
    "unclear": ("unclear",),
    "reviewed": ("reviewed",),
}
STRUCTURAL_KINDS = ("split", "unsplit")
SUGGESTION_KINDS = ("dismiss", "undismiss")
KINDS = (*KIND_FIELDS, *STRUCTURAL_KINDS, *SUGGESTION_KINDS)
EXCLUDE_REASONS = ("bleed", "non_participant", "noise", "duplicate", "other")


@dataclass
class EffectiveLine:
    id: str
    base_line_id: str  # the frozen base line this derives from (itself, or a split ancestor)
    parent_id: str | None
    participant_id: str
    track_id: str
    start_offset_ns: int
    end_offset_ns: int
    text: str
    base: dict[str, Any] = field(repr=False)  # the frozen base line record
    excluded: str | None = None
    unclear: str | None = None
    reviewed: bool = False
    hidden: bool = False  # a split parent
    children: list[str] = field(default_factory=list)
    correction_ids: list[str] = field(default_factory=list)
    last_event_by_field: dict[str, str] = field(default_factory=dict)

    def value(self, name: str) -> Any:
        return getattr(self, name)

    @property
    def corrected(self) -> bool:
        """True if anything other than a 'reviewed' mark changed this line."""
        return any(k != "reviewed" for k in self.last_event_by_field) or self.parent_id is not None

    @property
    def raw_text(self) -> str:
        return self.base["text"]


@dataclass
class Conflict:
    seq: int | None
    event_id: str | None
    reason: str


@dataclass
class FoldState:
    lines: dict[str, EffectiveLine]
    dismissed: set[str] = field(default_factory=set)
    revision: int = 0
    conflicts: list[Conflict] = field(default_factory=list)
    applied: list[dict[str, Any]] = field(default_factory=list)

    def visible(self) -> list[EffectiveLine]:
        """Lines in effect (split parents hidden), excluded ones included, time order."""
        return sorted(
            (x for x in self.lines.values() if not x.hidden),
            key=lambda x: (x.start_offset_ns, x.end_offset_ns, x.participant_id, x.id),
        )


def initial_lines(base_lines: list[dict[str, Any]]) -> dict[str, EffectiveLine]:
    out = {}
    for b in base_lines:
        out[b["id"]] = EffectiveLine(
            id=b["id"],
            base_line_id=b["id"],
            parent_id=None,
            participant_id=b["speaker"]["participant_id"],
            track_id=b["source"]["track_id"],
            start_offset_ns=b["start_offset_ns"],
            end_offset_ns=b["end_offset_ns"],
            text=b["text"],
            base=b,
        )
    return out


def check_event(state: FoldState, ev: dict[str, Any]) -> str | None:
    """Why ``ev`` cannot apply to ``state`` (None if it can). Never mutates."""
    kind = ev.get("kind")
    if kind not in KINDS:
        return f"unknown kind {kind!r}"
    seq = ev.get("seq")
    if not isinstance(seq, int) or seq <= state.revision:
        return f"seq {seq!r} is not after revision {state.revision}"
    before, after = ev.get("before") or {}, ev.get("after") or {}
    if kind in SUGGESTION_KINDS:
        key = after.get("key")
        if not isinstance(key, str) or not key:
            return "a dismissal needs a suggestion key"
        if kind == "undismiss" and key not in state.dismissed:
            return "suggestion is not dismissed"
        return None
    line = state.lines.get((ev.get("target") or {}).get("line_id", ""))
    if line is None:
        return "target line does not exist"
    if kind == "unsplit":
        if not line.hidden or len(line.children) != 2:
            return "line is not split"
        for cid in line.children:
            child = state.lines.get(cid)
            if child is None or child.children or child.correction_ids != [ev.get("reverts")]:
                return "a part of this split was corrected since; revert that first"
        return None
    if line.hidden:
        return "line was split; correct its parts instead"
    for name, value in before.items():
        if line.value(name) != value:
            return f"{name} is {line.value(name)!r}, expected {value!r}"
    if kind == "split":
        at = after.get("at_ns")
        children = after.get("children") or []
        if not isinstance(at, int) or not line.start_offset_ns < at < line.end_offset_ns:
            return "split point must fall strictly inside the line"
        if len(children) != 2 or any(c.get("id") in state.lines for c in children):
            return "a split needs two new part IDs"
        if set(before) != {"text", "start_offset_ns", "end_offset_ns"}:
            return "a split must record the text and bounds it replaces"
        return None
    fields = KIND_FIELDS[kind]
    if set(after) != set(fields) or set(before) != set(fields):
        return f"{kind} must change exactly {', '.join(fields)}"
    if kind == "bounds" and not after["start_offset_ns"] < after["end_offset_ns"]:
        return "start must be before end"
    if kind == "text" and not isinstance(after["text"], str):
        return "text must be a string"
    if kind == "exclude" and after["excluded"] not in (None, *EXCLUDE_REASONS):
        return f"unknown exclusion reason {after['excluded']!r}"
    if kind == "reviewed" and not isinstance(after["reviewed"], bool):
        return "reviewed must be true or false"
    return None


def apply_event(state: FoldState, ev: dict[str, Any]) -> None:
    """Apply an event that ``check_event`` accepted."""
    kind, after = ev["kind"], ev.get("after") or {}
    state.revision = ev["seq"]
    state.applied.append(ev)
    if kind == "dismiss":
        state.dismissed.add(after["key"])
        return
    if kind == "undismiss":
        state.dismissed.discard(after["key"])
        return
    line = state.lines[ev["target"]["line_id"]]
    if kind == "split":
        at = after["at_ns"]
        bounds = [(line.start_offset_ns, at), (at, line.end_offset_ns)]
        for child, (start, end) in zip(after["children"], bounds, strict=True):
            state.lines[child["id"]] = EffectiveLine(
                id=child["id"],
                base_line_id=line.base_line_id,
                parent_id=line.id,
                participant_id=line.participant_id,
                track_id=line.track_id,
                start_offset_ns=start,
                end_offset_ns=end,
                text=child["text"],
                base=line.base,
                excluded=line.excluded,
                unclear=line.unclear,
                correction_ids=[ev["id"]],
            )
        line.hidden = True
        line.children = [c["id"] for c in after["children"]]
        line.correction_ids.append(ev["id"])
        return
    if kind == "unsplit":
        for cid in line.children:
            del state.lines[cid]
        line.children = []
        line.hidden = False
        line.correction_ids.append(ev["id"])
        return
    for name, value in after.items():
        setattr(line, name, value)
        line.last_event_by_field[name] = ev["id"]
    line.correction_ids.append(ev["id"])


def fold(
    base_lines: list[dict[str, Any]],
    events: list[dict[str, Any]],
    *,
    upto: int | None = None,
    base_id: str | None = None,
) -> FoldState:
    """The effective transcript after the events with ``seq <= upto`` (all if None)."""
    state = FoldState(lines=initial_lines(base_lines))
    for ev in events:
        seq = ev.get("seq")
        if upto is not None and isinstance(seq, int) and seq > upto:
            break
        target_base = (ev.get("target") or {}).get("base_id")
        problem = (
            f"event belongs to review base {target_base}, not {base_id}"
            if base_id is not None and target_base != base_id
            else check_event(state, ev)
        )
        if problem:
            state.conflicts.append(Conflict(seq, ev.get("id"), problem))
            continue
        apply_event(state, ev)
    return state
