"""Evaluation of glossary hints: whole-session hinted runs, names taken from them,
and a stratified listening sample (protocol: docs/plans/phase-2-hint-evaluation.md).

Every rule here was fixed before the hinted runs were scored, so the result cannot
be tuned to the data: the name-taking rule, the strata and the scores.

Methods compared, per review-base line:
- ``O``: the original transcript line;
- ``A``, ``B``, ``C``…: what each hinted comparison run heard in the same span
  (direct use);
- ``NA``, ``NB``, ``NC``…: ``O`` with only the names taken from that run;
- ``P``: a control run with the same settings and no hint (rerun noise), with no
  names taken from it.
"""

from __future__ import annotations

import json
import random
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from historia.evaluation.metrics import stock_hallucination, wer
from historia.review.base import corrections_dir
from historia.review.matching import fold, similarity, tokens
from historia.review.session import ReviewSession
from historia.review.suggestions import ordinary_phrase

PROTOCOL = "hint-evaluation@2"
# Name-taking rule (fixed in advance): the heard words must sound like the name and
# must not be much shorter than it, so "lui" never becomes "Blingui".
SIMILARITY = 0.6
MIN_LENGTH_RATIO = 0.6
STRATA_SIZES = {"risky": 40, "other": 70, "control": 50}
SAMPLE_FILE = "verification-sample.json"  # beside the review base, written once


def load_sample(review: ReviewSession) -> dict[str, Any] | None:
    """The listening sample recorded beside this review base, if there is one."""
    path = corrections_dir(review.vault) / SAMPLE_FILE
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if review.base is None or data.get("base_id") != review.base.id:
        return None
    return dict(data)


def run_texts(vault_root: Path, run_id: str, base_lines: list[dict[str, Any]]) -> dict[str, str]:
    """Base line id -> what a run heard in that line's span on its track (words are
    assigned by the midpoint of their timestamps)."""
    by_track: dict[str, list[tuple[int, str]]] = {}
    path = vault_root / "stt" / run_id / "segments.jsonl"
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        seg = json.loads(raw)
        for w in seg.get("words") or []:
            mid = (w["start_offset_ns"] + w["end_offset_ns"]) // 2
            by_track.setdefault(seg["track_id"], []).append((mid, w["text"]))
    for items in by_track.values():
        items.sort()
    out = {}
    for line in base_lines:
        heard = "".join(
            t
            for mid, t in by_track.get(line["source"]["track_id"], [])
            if line["start_offset_ns"] <= mid < line["end_offset_ns"]
        )
        out[line["id"]] = " ".join(heard.split())
    return out


def names_in(text: str, names: list[str]) -> Counter[str]:
    """How often each name appears in ``text`` (folded, whole words)."""
    words = [t.folded for t in tokens(text)]
    out: Counter[str] = Counter()
    for name in names:
        want = [t.folded for t in tokens(name)]
        if not want:
            continue
        n = len(want)
        out[name] += sum(1 for i in range(len(words) - n + 1) if words[i : i + n] == want)
    return +out


@dataclass(frozen=True)
class Swap:
    heard: str  # words of the original replaced
    name: str


def take_names(original: str, hinted: str, names: list[str]) -> tuple[str, list[Swap]]:
    """``original`` with only the glossary names of ``hinted`` taken over.

    Words are aligned; inside each changed block, a name written by the hinted run
    replaces the one- or two-word span of the original that sounds most like it,
    if that span is similar enough and not much shorter. Nothing else changes.
    """
    known = {fold(n): n for n in names}
    ta, tb = tokens(original), tokens(hinted)
    a, b = [t.folded for t in ta], [t.folded for t in tb]
    edits: list[tuple[int, int, str]] = []
    swaps: list[Swap] = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "replace":
            continue
        used: set[int] = set()
        for j in range(j1, j2):
            name = known.get(b[j])
            if name is None:
                continue
            best: tuple[float, int, int] | None = None
            for i in range(i1, i2):
                for k in (1, 2):
                    span = set(range(i, i + k))
                    if i + k > i2 or span & used:
                        continue
                    heard = original[ta[i].start : ta[i + k - 1].end]
                    if len(fold(heard).replace(" ", "")) < MIN_LENGTH_RATIO * len(fold(name)):
                        continue
                    s = similarity(heard, name)
                    if best is None or s > best[0]:
                        best = (s, i, k)
            if best is None or best[0] < SIMILARITY:
                continue
            _, i, k = best
            used |= set(range(i, i + k))
            edits.append((ta[i].start, ta[i + k - 1].end, name))
            swaps.append(Swap(original[ta[i].start : ta[i + k - 1].end], name))
    out = original
    for start, end, name in sorted(edits, reverse=True):
        out = out[:start] + name + out[end:]
    return out, swaps


def risky(swap: Swap) -> bool:
    """The name replaced ordinary lowercase French words ("ce corne", "lui")."""
    return not swap.heard[:1].isupper() and ordinary_phrase(swap.heard, ("fr",))


@dataclass
class LineCase:
    line_id: str
    texts: dict[str, str]
    stratum: str
    risky_swaps: list[Swap] = field(default_factory=list)


CONTROLS = ("P",)  # runs without a hint: nothing is taken from them


def methods(run_labels: list[str]) -> list[str]:
    """``["A", "B", "P"]`` -> ``["O", "A", "B", "P", "NA", "NB"]``."""
    return ["O", *run_labels, *(f"N{x}" for x in run_labels if x not in CONTROLS)]


def cases(
    base_lines: list[dict[str, Any]], runs: dict[str, dict[str, str]], names: list[str]
) -> list[LineCase]:
    """Every base line with its versions (see ``methods``) and its stratum."""
    out = []
    for line in base_lines:
        o = line.get("text", "")
        if not o.strip():
            continue
        texts = {"O": o}
        bad: list[Swap] = []
        for label, heard in runs.items():
            texts[label] = heard.get(line["id"], "")
        for label in runs:
            if label in CONTROLS:
                continue
            texts[f"N{label}"], swaps = take_names(o, texts[label], names)
            bad += [s for s in swaps if risky(s)]
        found = {frozenset(names_in(t, names).items()) for t in texts.values()}
        if len(found) == 1:
            stratum = "control"
        elif bad:
            stratum = "risky"
        else:
            stratum = "other"
        out.append(LineCase(line["id"], texts, stratum, bad))
    return out


def draw(all_cases: list[LineCase], seed: int) -> dict[str, Any]:
    """The listening sample: a seeded random draw per stratum, shuffled together so
    the reviewer cannot tell the strata apart."""
    rng = random.Random(seed)  # noqa: S311 - reproducible sampling, not security
    population = Counter(c.stratum for c in all_cases)
    chosen: list[str] = []
    drawn = {}
    for stratum, size in STRATA_SIZES.items():
        pool = sorted(c.line_id for c in all_cases if c.stratum == stratum)
        pick = rng.sample(pool, min(size, len(pool)))
        drawn[stratum] = pick
        chosen += pick
    rng.shuffle(chosen)
    return {
        "protocol": PROTOCOL,
        "seed": seed,
        "rules": {"similarity": SIMILARITY, "min_length_ratio": MIN_LENGTH_RATIO},
        "population": dict(population),
        "strata": drawn,
        "line_ids": chosen,
    }


@dataclass
class Gold:
    text: str
    verified: bool  # every part reviewed (✓), none unclear
    cant_tell: bool  # marked unclear


def score(
    all_cases: list[LineCase],
    design: dict[str, Any],
    gold: dict[str, Gold],
    names: list[str],
) -> dict[str, Any]:
    """Scores per method, per stratum, and weighted up to the whole session."""
    by_id = {c.line_id: c for c in all_cases}
    population = design["population"]
    result: dict[str, Any] = {"protocol": PROTOCOL, "methods": {}, "checked": {}}
    for stratum, ids in design["strata"].items():
        ok = [i for i in ids if i in gold and gold[i].verified and not gold[i].cant_tell]
        result["checked"][stratum] = {
            "drawn": len(ids),
            "verified": len(ok),
            "cant_tell": sum(1 for i in ids if i in gold and gold[i].cant_tell),
        }
    labels = list(all_cases[0].texts) if all_cases else []
    for m in labels:
        per: dict[str, Any] = {}
        est_right = est_wrong = 0.0
        for stratum, ids in design["strata"].items():
            ok = [i for i in ids if i in gold and gold[i].verified and not gold[i].cant_tell]
            right = wrong = in_gold = lines_wrong = 0
            pairs = []
            for i in ok:
                g = names_in(gold[i].text, names)
                h = names_in(by_id[i].texts[m], names)
                hits = sum((g & h).values())
                right += hits
                wrong += sum(h.values()) - hits
                in_gold += sum(g.values())
                lines_wrong += sum(h.values()) > hits
                pairs.append((gold[i].text, by_id[i].texts[m]))
            per[stratum] = {
                "names_right": right,
                "names_wrong": wrong,
                "names_in_gold": in_gold,
                "lines_with_wrong_name": lines_wrong,
                "wer": wer(pairs).rate if pairs else None,
            }
            if ok:
                scale = population.get(stratum, 0) / len(ok)
                est_right += right * scale
                est_wrong += wrong * scale
        result["methods"][m] = {
            "strata": per,
            "session_estimate": {"names_right": round(est_right), "names_wrong": round(est_wrong)},
            "credit_lines": sum(1 for c in all_cases if stock_hallucination(c.texts[m])),
        }
    return result


__all__ = [
    "CONTROLS",
    "MIN_LENGTH_RATIO",
    "PROTOCOL",
    "SIMILARITY",
    "STRATA_SIZES",
    "Gold",
    "LineCase",
    "Swap",
    "cases",
    "draw",
    "load_sample",
    "methods",
    "names_in",
    "risky",
    "run_texts",
    "score",
    "take_names",
]
