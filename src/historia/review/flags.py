"""Flags that point a reviewer at likely problems, and the audit sample.

Flags are hints, never decisions: they change no text and exclude nothing. The
design study measured that confidence misses most name errors (names are
misheard *confidently*), so low confidence is a secondary flag; names are
handled by name cards and glossary suggestions.

The audit sample is a seeded random set of lines, stored once next to the review
base (``corrections/audit-sample.json``), so the same lines are offered after a
restart. Reviewing it carefully gives an unbiased error rate for the STT run and
reference text for ``historia eval``.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from historia.core.clock import iso_utc
from historia.review.base import corrections_dir
from historia.review.fold import EffectiveLine
from historia.review.matching import fold, tokens
from historia.review.session import ReviewError, ReviewSession
from historia.storage.atomic import write_new_file
from historia.storage.journal import dumps

LOW_PROBABILITY = 0.3
MIN_CONTENT_LETTERS = 4
LONG_LINE_NS = 15_000_000_000
BLEED_SIMILARITY = 0.75
BLEED_MIN_WORDS = 3
AUDIT_FILE = "audit-sample.json"
DEFAULT_AUDIT_SIZE = 100


@dataclass(frozen=True)
class Flag:
    kind: str  # "bleed", "low_confidence", "long"
    detail: str
    other_line_id: str | None = None


def _norm_words(text: str) -> list[str]:
    return [t.folded for t in tokens(text)]


def flags(review: ReviewSession) -> dict[str, list[Flag]]:
    """Line id -> flags, for lines in effect and not excluded."""
    lines = review.lines(include_excluded=False)
    out: dict[str, list[Flag]] = {}

    def add(line_id: str, flag: Flag) -> None:
        out.setdefault(line_id, []).append(flag)

    for line in lines:
        low = [
            w["text"].strip()
            for w in line.base.get("words") or []
            if w.get("probability") is not None
            and w["probability"] < LOW_PROBABILITY
            and len(fold(w["text"].strip())) >= MIN_CONTENT_LETTERS
            and line.start_offset_ns <= w["start_offset_ns"] < line.end_offset_ns
        ]
        if low and not line.reviewed and not line.corrected:
            add(line.id, Flag("low_confidence", "uncertain words: " + ", ".join(low[:5])))
        if line.end_offset_ns - line.start_offset_ns > LONG_LINE_NS:
            add(line.id, Flag("long", "longer than 15 s: may hide a pause or another voice"))

    # Bleed: the same words on two people's tracks at the same time.
    ordered = sorted(lines, key=lambda x: x.start_offset_ns)
    words = {x.id: _norm_words(x.text) for x in ordered}
    for i, a in enumerate(ordered):
        for b in ordered[i + 1 :]:
            if b.start_offset_ns >= a.end_offset_ns:
                break
            if a.track_id == b.track_id:
                continue
            wa, wb = words[a.id], words[b.id]
            if len(wa) < BLEED_MIN_WORDS or len(wb) < BLEED_MIN_WORDS:
                continue
            ratio = SequenceMatcher(None, " ".join(wa), " ".join(wb), autojunk=False).ratio()
            if ratio >= BLEED_SIMILARITY:
                na = review.participant_name(a.participant_id)
                nb = review.participant_name(b.participant_id)
                add(a.id, Flag("bleed", f"same words as {nb} at the same time", b.id))
                add(b.id, Flag("bleed", f"same words as {na} at the same time", a.id))
    return out


def load_audit_sample(review: ReviewSession) -> list[str] | None:
    path = corrections_dir(review.vault) / AUDIT_FILE
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if review.base is None or data.get("base_id") != review.base.id:
        return None
    return list(data["line_ids"])


def create_audit_sample(
    review: ReviewSession, author: str, size: int = DEFAULT_AUDIT_SIZE, seed: int | None = None
) -> list[str]:
    """Pick and store a random, spread-out sample of base lines (once per base).

    Spread: lines are drawn round-robin over speakers and over the three thirds of
    the session, so a talkative player or a long scene cannot dominate.
    """
    if review.read_only:
        raise ReviewError("this review is open read-only")
    existing = load_audit_sample(review)
    if existing is not None:
        return existing
    review.ensure_base(author)  # the sample refers to frozen base lines
    assert review.base is not None
    seed = random.SystemRandom().randrange(2**32) if seed is None else seed
    rng = random.Random(seed)  # noqa: S311 - reproducible sampling, not security
    base = [x for x in review.base.lines if x.get("text", "").strip()]
    if not base:
        return []
    t0 = min(x["start_offset_ns"] for x in base)
    t1 = max(x["end_offset_ns"] for x in base)
    span = max(1, t1 - t0)
    strata: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for x in base:
        third = min(2, (x["start_offset_ns"] - t0) * 3 // span)
        strata.setdefault((x["speaker"]["participant_id"], third), []).append(x)
    pools = [rng.sample(v, len(v)) for _, v in sorted(strata.items())]
    rng.shuffle(pools)
    chosen: list[str] = []
    while len(chosen) < min(size, len(base)):
        for pool in pools:
            if pool and len(chosen) < size:
                chosen.append(pool.pop()["id"])
    record = {
        "schema_version": 1,
        "base_id": review.base.id,
        "seed": seed,
        "size": len(chosen),
        "created_utc": iso_utc(review.clock.utc_now()),
        "created_by": author,
        "line_ids": chosen,
    }
    write_new_file(
        corrections_dir(review.vault) / AUDIT_FILE, (dumps(record) + "\n").encode("utf-8")
    )
    return chosen


def audit_lines(review: ReviewSession) -> list[EffectiveLine]:
    """The audit sample as lines in effect (split parts replace their parent)."""
    ids = load_audit_sample(review) or []
    out = []
    for base_id in ids:
        line = review.state.lines.get(base_id)
        stack = [line] if line else []
        while stack:
            current = stack.pop(0)
            if current.hidden:
                stack[:0] = [review.state.lines[c] for c in current.children]
            else:
                out.append(current)
    return out
