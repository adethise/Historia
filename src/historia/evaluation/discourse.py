"""Fixture regression for ``classify-discourse`` (docs/plans/phase-3.md §6).

The fixtures are joined into one invented session, with 20 s of silence between them,
and go through the skill's own windows, prompt, provider call and validation. Scores:

- *dangerous errors*: a line that must not assert an event is labelled so (gate: none);
- agreement on ``mode`` and ``fiction`` over lines with accepted values (gate: 85 %).

Small and invented, by the prompt's own author: it catches regressions, and says little
about accuracy on real sessions.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from historia.core.models import NS_PER_S
from historia.skills.classify import schema as S
from historia.skills.classify.prompt import Seat, render_system, render_window
from historia.skills.classify.run import window_schema
from historia.skills.classify.schema import LabelSet
from historia.skills.classify.validate import OutputInvalid, validate
from historia.skills.classify.windows import SourceLine, plan_windows
from historia.skills.provider import ModelProvider, ModelRequest, Usage

SCORED = ("mode", "fiction", "sincerity", "act")
GATED = ("mode", "fiction")
GATE = 0.85
CAST = (
    Seat("GM", "gm"),
    Seat("P1", "player", ("Orsane",)),
    Seat("P2", "player", ("Dagmar",)),
    Seat("P3", "player", ("Liorel",)),
    Seat("P4", "player", ("Brunehaut",)),
)
PAUSE_S, LINE_S, GAP_S = 20, 3, 1


@dataclass(frozen=True)
class FixtureLine:
    id: str  # "<fixture>:<line number>"
    who: str
    text: str
    accepted: dict[str, tuple[str, ...]] = field(default_factory=dict)
    event: bool | None = None  # must (not) assert an event; None: not scored


def _parse_line(fixture: str, n: int, raw: str) -> FixtureLine:
    where = f"{fixture}:{n}"
    speech, _, expected = raw.partition("||")
    who, sep, text = speech.partition("|")
    if not sep or who.strip() not in {s.participant_id for s in CAST} or not text.strip():
        raise ValueError(f"{where}: expected 'WHO | text'")
    accepted: dict[str, tuple[str, ...]] = {}
    event: bool | None = None
    for word in expected.split():
        if word in ("event", "noevent"):
            event = word == "event"
            continue
        name, sep, values = word.partition("=")
        known = S.DIMENSIONS.get(name)
        chosen = tuple(values.split(","))
        if name not in SCORED or known is None or any(v not in known for v in chosen):
            raise ValueError(f"{where}: unknown expectation {word!r}")
        accepted[name] = chosen
    if event is None and "fiction" in accepted:
        real = set(accepted["fiction"]) & {"narrated", "declared"}
        if not real:
            event = False
        elif real == set(accepted["fiction"]):
            event = True
    return FixtureLine(where, who.strip(), text.strip(), accepted, event)


def load_fixtures(folder: Path) -> list[list[FixtureLine]]:
    out = []
    for path in sorted(folder.glob("*.txt")):
        rows = [
            _parse_line(path.stem, n, raw)
            for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if raw.strip() and not raw.startswith("#")
        ]
        out.append(rows)
    return out


def source(fixtures: list[list[FixtureLine]]) -> list[SourceLine]:
    lines, t = [], 0
    for rows in fixtures:
        for r in rows:
            lines.append(SourceLine(r.id, r.who, t * NS_PER_S, (t + LINE_S) * NS_PER_S, r.text))
            t += LINE_S + GAP_S
        t += PAUSE_S
    return lines


@dataclass
class Score:
    model: str
    dangerous: list[str] = field(default_factory=list)  # "<line id>: <labels>"
    missed_events: list[str] = field(default_factory=list)
    wrong: list[str] = field(default_factory=list)
    agreement: dict[str, tuple[int, int]] = field(default_factory=dict)  # right, scored
    invalid_windows: list[str] = field(default_factory=list)
    warnings: int = 0
    usage: Usage = field(default_factory=Usage)
    cost_usd: float | None = None
    seconds: float = 0.0  # time spent waiting for the model

    def rate(self, name: str) -> float:
        right, total = self.agreement.get(name, (0, 0))
        return right / total if total else 0.0

    @property
    def passed(self) -> bool:
        return (
            not self.dangerous
            and not self.invalid_windows
            and all(self.rate(n) >= GATE for n in GATED)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "passed": self.passed,
            "dangerous": self.dangerous,
            "missed_events": self.missed_events,
            "agreement": {
                n: {"right": r, "scored": t, "rate": round(self.rate(n), 3)}
                for n, (r, t) in self.agreement.items()
            },
            "wrong": self.wrong,
            "invalid_windows": self.invalid_windows,
            "warnings": self.warnings,
            "usage": self.usage.to_dict(),
            "cost_usd": self.cost_usd,
            "seconds": round(self.seconds, 1),
        }


def score_labels(
    fixtures: list[list[FixtureLine]], labels: dict[str, tuple[LabelSet, ...]], score: Score
) -> Score:
    counts = {n: [0, 0] for n in SCORED}
    for row in (r for rows in fixtures for r in rows):
        sets = labels.get(row.id)
        if sets is None:  # its window was refused; reported there
            continue
        said = " | ".join(f"{s.mode}/{s.act}/{s.sincerity}/{s.fiction}" for s in sets)
        asserts = any(s.asserts_event for s in sets)
        if row.event is False and asserts:
            score.dangerous.append(f"{row.id}: {said}")
        if row.event is True and not asserts:
            score.missed_events.append(f"{row.id}: {said}")
        for name, accepted in row.accepted.items():
            counts[name][1] += 1
            if any(getattr(s, name) in accepted for s in sets):
                counts[name][0] += 1
            else:
                score.wrong.append(f"{row.id}: {name} should be {'/'.join(accepted)}; got {said}")
    score.agreement = {n: (right, total) for n, (right, total) in counts.items()}
    return score


def run_fixtures(
    folder: Path,
    provider: ModelProvider,
    model: str,
    *,
    effort: str = "medium",
    max_output_tokens: int = 32_000,
) -> Score:
    """One pass, one attempt per window. Raises ``ProviderError``."""
    fixtures = load_fixtures(folder)
    seats = list(CAST)
    system = render_system(seats, [])
    score = Score(model)
    labels: dict[str, tuple[LabelSet, ...]] = {}
    for window in plan_windows(source(fixtures)):
        started = time.monotonic()
        response = provider.complete(
            ModelRequest(
                system,
                render_window(window, seats),
                window_schema(provider, window, S.output_schema()),
                model,
                effort,
                max_output_tokens,
            )
        )
        score.seconds += time.monotonic() - started
        score.usage += response.usage
        try:
            if response.stop_reason != "end":
                raise OutputInvalid([f"stopped early: {response.stop_reason}"])
            result = validate(response.text, window)
        except OutputInvalid as e:
            score.invalid_windows.append(f"{window.name}: {e}")
            continue
        score.warnings += len(result.warnings)
        labels.update({x.line_id: x.sets for x in result.lines})
    score.cost_usd = provider.cost_usd(model, score.usage)
    return score_labels(fixtures, labels, score)


def summary_lines(score: Score) -> list[str]:
    out = [f"{score.model}: {'PASSED' if score.passed else 'FAILED'}"]
    out.append(f"dangerous errors: {len(score.dangerous)} (gate: 0)")
    out += [f"  {x}" for x in score.dangerous]
    for name in SCORED:
        right, total = score.agreement.get(name, (0, 0))
        gate = f" (gate: {GATE:.0%})" if name in GATED else ""
        out.append(f"{name}: {right}/{total} = {score.rate(name):.0%}{gate}")
    out.append(f"events not labelled as events: {len(score.missed_events)}")
    out += [f"  {x}" for x in score.wrong]
    out += [f"refused window {x}" for x in score.invalid_windows]
    cost = "unknown" if score.cost_usd is None else f"${score.cost_usd:.3f}"
    out.append(f"cost: {cost}, {score.usage.output_tokens:,} output tokens")
    if score.seconds:
        rate = score.usage.output_tokens / score.seconds
        out.append(f"time: {score.seconds:.0f} s ({rate:.0f} output tokens/s)")
    return out
