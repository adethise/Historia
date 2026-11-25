"""Raw model text -> checked labels (ADR 0014).

The provider may promise schema-conforming output; this module never relies on it.

- Hard problems (not JSON, unknown value, a target line missing, labelled twice, or
  not in the window) raise ``OutputInvalid``: nothing of that answer is used.
- Soft problems (a quote that cannot be located, a ``because`` pointing nowhere) drop
  that field, and are reported as warnings.

Messages name line numbers and fields only, never speech.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from historia.skills.classify.schema import (
    DIMENSIONS,
    MAX_BECAUSE,
    OUTCOMES,
    TOPICS,
    LabelSet,
)
from historia.skills.classify.windows import SourceLine, Window, text_hash


class OutputInvalid(Exception):
    """The answer breaks the contract; ``errors`` says how."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:5]))
        self.errors = errors


@dataclass(frozen=True)
class Exchange:
    number: int
    what: str
    outcome: str
    doubt: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "what": self.what,
            "outcome": self.outcome,
            "doubt": self.doubt,
        }


@dataclass(frozen=True)
class LineLabels:
    line_id: str
    text_sha256: str
    exchange: int | None
    sets: tuple[LabelSet, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "line_id": self.line_id,
            "text_sha256": self.text_sha256,
            "exchange": self.exchange,
            "sets": [s.to_dict() for s in self.sets],
        }


@dataclass
class WindowResult:
    exchanges: list[Exchange]
    lines: list[LineLabels]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "exchanges": [e.to_dict() for e in self.exchanges],
            "lines": [x.to_dict() for x in self.lines],
            "warnings": self.warnings,
        }


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _value(raw: Any, allowed: tuple[str, ...]) -> str | None:
    """Enum casing is not guaranteed by providers, so compare case-insensitively."""
    return raw.lower() if isinstance(raw, str) and raw.lower() in allowed else None


_PLAIN = {"’": "'", "‘": "'", "“": '"', "”": '"', " ": " "}


def _simple(text: str) -> str:
    """Same length as ``text``: typographic quotes and case ignored, one to one."""
    out = []
    for c in text:
        low = c.lower()
        c = low if len(low) == 1 else c
        out.append(_PLAIN.get(c, c))
    return "".join(out)


def locate(text: str, quote: str, taken: list[tuple[int, int]]) -> tuple[int, int] | None:
    """The first place ``quote`` occurs in ``text`` outside the spans already taken."""
    quote = quote.strip()
    if not quote:
        return None
    for hay, needle in ((text, quote), (_simple(text), _simple(quote))):
        at = hay.find(needle)
        while at >= 0:
            span = (at, at + len(needle))
            if all(span[1] <= a or span[0] >= b for a, b in taken):
                return span
            at = hay.find(needle, at + 1)
    return None


def _note(value: Any) -> str | None:
    return (" ".join(value.split()) or None) if isinstance(value, str) else None


def _exchanges(raw: list[Any], errors: list[str], warnings: list[str]) -> dict[int, Exchange]:
    out: dict[int, Exchange] = {}
    for e in raw:
        if not isinstance(e, dict) or not _is_int(e.get("ex")):
            errors.append("an exchange has no number")
            continue
        if e["ex"] in out:
            errors.append(f"exchange {e['ex']} is described twice")
            continue
        outcome = _value(e.get("outcome"), OUTCOMES)
        if outcome is None:
            errors.append(f"exchange {e['ex']}: unknown outcome")
            continue
        what = _note(e.get("what")) or ""
        if not what:
            warnings.append(f"exchange {e['ex']} has no description")
        out[e["ex"]] = Exchange(e["ex"], what, outcome, _note(e.get("doubt")))
    return out


def _because(
    raw: Any, n: int, numbered: dict[int, SourceLine], warnings: list[str]
) -> tuple[str, ...]:
    out: list[str] = []
    for b in raw if isinstance(raw, list) else []:
        if not _is_int(b) or b not in numbered:
            warnings.append(f"line {n}: 'because' points outside the window")
        elif b != n and numbered[b].id not in out and len(out) < MAX_BECAUSE:
            out.append(numbered[b].id)
    return tuple(out)


def _label_sets(
    n: int,
    items: list[dict[str, Any]],
    numbered: dict[int, SourceLine],
    errors: list[str],
    warnings: list[str],
) -> tuple[LabelSet, ...]:
    """The label sets of one line, in text order. Appends to errors and warnings."""
    sets: list[LabelSet] = []
    taken: list[tuple[int, int]] = []
    for item in items:
        values: dict[str, str] = {}
        for name, allowed in DIMENSIONS.items():
            v = _value(item.get(name), allowed)
            if v is None:
                errors.append(f"line {n}: unknown {name}")
            else:
                values[name] = v
        raw_topic = item.get("topic")
        topic = [_value(t, TOPICS) for t in raw_topic] if isinstance(raw_topic, list) else [None]
        if None in topic:
            errors.append(f"line {n}: unknown topic")
        if not isinstance(item.get("garbled"), bool):
            errors.append(f"line {n}: garbled must be true or false")
        if len(values) != len(DIMENSIONS):
            continue
        if not topic:
            warnings.append(f"line {n} has no topic; set to unclear")
            topic = ["unclear"]
        quote, span, unanchored = _note(item.get("quote")), None, False
        if len(items) == 1:
            quote = None  # a single reading covers the whole line
        elif quote is None:
            unanchored = True
            warnings.append(f"line {n}: a part has no quote")
        else:
            span = locate(numbered[n].text, quote, taken)
            if span is None:
                unanchored = True
                warnings.append(f"line {n}: a quote was not found in the line")
            else:
                taken.append(span)
        note = _note(item.get("note"))
        if values["confidence"] == "low" and note is None:
            warnings.append(f"line {n}: low confidence without a note")
        sets.append(
            LabelSet(
                topic=tuple(dict.fromkeys(t for t in topic if t)),
                mode=values["mode"],
                act=values["act"],
                sincerity=values["sincerity"],
                fiction=values["fiction"],
                confidence=values["confidence"],
                garbled=item.get("garbled") is True,
                because=_because(item.get("because"), n, numbered, warnings),
                note=note,
                span=span,
                quote=quote,
                unanchored=unanchored,
            )
        )
    sets.sort(key=lambda s: (s.span is None, s.span or (0, 0)))
    return tuple(sets)


def validate(text: str, window: Window) -> WindowResult:
    try:
        data = json.loads(text)
    except ValueError as e:
        raise OutputInvalid([f"not JSON: {e.__class__.__name__}"]) from e
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("lines"), list)
        or not isinstance(data.get("exchanges"), list)
    ):
        raise OutputInvalid(["expected an object with 'exchanges' and 'lines' lists"])
    errors: list[str] = []
    warnings: list[str] = []
    numbered = window.numbered()
    target_n = {n for n, r in numbered.items() if r.id in window.target_ids}
    exchanges = _exchanges(data["exchanges"], errors, warnings)

    by_line: dict[int, list[dict[str, Any]]] = {}
    for item in data["lines"]:
        n = item.get("n") if isinstance(item, dict) else None
        if not _is_int(n):
            errors.append("a label has no line number")
        elif n not in numbered:
            errors.append(f"line {n} is not in this window")
        elif n not in target_n:
            # The window that has this line as a target decides it.
            warnings.append(f"line {n} is context; its labels were ignored")
        else:
            by_line.setdefault(n, []).append(item)
    missing = sorted(target_n - by_line.keys())
    if missing:
        errors.append(f"{len(missing)} line(s) not labelled: {missing[:10]}")

    lines: list[LineLabels] = []
    for n in sorted(by_line):  # local numbers follow time order
        items, row = by_line[n], numbered[n]
        if sum(1 for i in items if not _note(i.get("quote"))) > 1:
            errors.append(f"line {n} is labelled twice without quotes")
            continue
        exchange = next(
            (i["ex"] for i in items if _is_int(i.get("ex")) and i["ex"] in exchanges), None
        )
        if exchange is None:
            warnings.append(f"line {n}: unknown exchange")
        sets = _label_sets(n, items, numbered, errors, warnings)
        lines.append(LineLabels(row.id, text_hash(row.text), exchange, sets))
    if errors:
        raise OutputInvalid(errors)
    return WindowResult(list(exchanges.values()), lines, warnings)
