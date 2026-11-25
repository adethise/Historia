"""Transcript quality metrics, plain Python (design study §8).

- WER / CER after light normalization: lowercase, punctuation removed, **accents
  kept** (French spelling matters). ``accents=False`` gives the folded variant.
- Name precision / recall per glossary name, counted per line: a name in the
  hypothesis where the reference has none lowers precision (this catches an
  ordinary word turned into a character name).
- Damage rate: of lines a reviewer confirmed unchanged, how many a new
  configuration would change.

Aggregate WER alone can look excellent while the most important names are
wrong, so reports always show names separately.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from historia.review.matching import fold

_WORD = re.compile(r"[\w'-]+", re.UNICODE)
STOCK_HALLUCINATIONS = (
    "sous-titr",
    "sous titr",
    "merci d'avoir regardé",
    "amara.org",
    "thanks for watching",
    "abonnez-vous",
)


def words(text: str, *, accents: bool = True) -> list[str]:
    text = text.replace("’", "'").casefold()
    if not accents:
        text = fold(text)
    return [w.strip("'-") for w in _WORD.findall(text) if w.strip("'-")]


def edit_counts(ref: list[str], hyp: list[str]) -> tuple[int, int, int]:
    """(substitutions, deletions, insertions) of a minimal alignment."""
    n, m = len(ref), len(hyp)
    # dp[i][j] = (cost, subs, dels, ins)
    prev = [(j, 0, 0, j) for j in range(m + 1)]
    for i in range(1, n + 1):
        cur = [(i, 0, i, 0)]
        for j in range(1, m + 1):
            if ref[i - 1] == hyp[j - 1]:
                best = prev[j - 1]
            else:
                c_sub, c_del, c_ins = prev[j - 1], prev[j], cur[j - 1]
                options = [
                    (c_sub[0] + 1, c_sub[1] + 1, c_sub[2], c_sub[3]),
                    (c_del[0] + 1, c_del[1], c_del[2] + 1, c_del[3]),
                    (c_ins[0] + 1, c_ins[1], c_ins[2], c_ins[3] + 1),
                ]
                best = min(options)
            cur.append(best)
        prev = cur
    _, s, d, ins = prev[m]
    return s, d, ins


@dataclass
class ErrorRate:
    reference: int = 0
    substitutions: int = 0
    deletions: int = 0
    insertions: int = 0

    def add(self, ref: list[str], hyp: list[str]) -> None:
        s, d, i = edit_counts(ref, hyp)
        self.reference += len(ref)
        self.substitutions += s
        self.deletions += d
        self.insertions += i

    @property
    def rate(self) -> float | None:
        if not self.reference:
            return None
        return (self.substitutions + self.deletions + self.insertions) / self.reference

    def as_dict(self) -> dict[str, object]:
        return {
            "reference": self.reference,
            "substitutions": self.substitutions,
            "deletions": self.deletions,
            "insertions": self.insertions,
            "rate": None if self.rate is None else round(self.rate, 4),
        }


def wer(pairs: list[tuple[str, str]], *, accents: bool = True) -> ErrorRate:
    """Word error rate over ``(reference, hypothesis)`` pairs."""
    out = ErrorRate()
    for ref, hyp in pairs:
        out.add(words(ref, accents=accents), words(hyp, accents=accents))
    return out


def cer(pairs: list[tuple[str, str]]) -> ErrorRate:
    """Character error rate (spaces collapsed, accents and case kept as written)."""
    out = ErrorRate()
    for ref, hyp in pairs:
        out.add(list(" ".join(words(ref))), list(" ".join(words(hyp))))
    return out


@dataclass
class NameScore:
    name: str
    in_reference: int = 0
    in_hypothesis: int = 0
    hits: int = 0

    @property
    def precision(self) -> float | None:
        return self.hits / self.in_hypothesis if self.in_hypothesis else None

    @property
    def recall(self) -> float | None:
        return self.hits / self.in_reference if self.in_reference else None

    @property
    def f1(self) -> float | None:
        p, r = self.precision, self.recall
        if not p or not r:
            return None if p is None or r is None else 0.0
        return 2 * p * r / (p + r)

    def as_dict(self) -> dict[str, object]:
        def r4(x: float | None) -> float | None:
            return None if x is None else round(x, 4)

        return {
            "name": self.name,
            "in_reference": self.in_reference,
            "in_hypothesis": self.in_hypothesis,
            "hits": self.hits,
            "precision": r4(self.precision),
            "recall": r4(self.recall),
            "f1": r4(self.f1),
        }


def _count(tokens: list[str], name: list[str]) -> int:
    n = len(name)
    return sum(1 for i in range(len(tokens) - n + 1) if tokens[i : i + n] == name)


def name_scores(pairs: list[tuple[str, str]], names: list[str]) -> list[NameScore]:
    """Per-name precision/recall, counted per line (exact spelling, case-insensitive)."""
    out = []
    for name in names:
        target = words(name)
        if not target:
            continue
        score = NameScore(name)
        for ref, hyp in pairs:
            r, h = _count(words(ref), target), _count(words(hyp), target)
            score.in_reference += r
            score.in_hypothesis += h
            score.hits += min(r, h)
        out.append(score)
    return out


@dataclass
class Damage:
    confirmed_lines: int = 0
    changed: int = 0
    examples: list[str] = field(default_factory=list)  # line ids

    @property
    def rate(self) -> float | None:
        return self.changed / self.confirmed_lines if self.confirmed_lines else None


def damage(confirmed: list[tuple[str, str, str]]) -> Damage:
    """``(line_id, confirmed_text, new_hypothesis)``: share of confirmed lines changed."""
    out = Damage()
    for line_id, ref, hyp in confirmed:
        out.confirmed_lines += 1
        if words(ref) != words(hyp):
            out.changed += 1
            out.examples.append(line_id)
    return out


def stock_hallucination(text: str) -> bool:
    low = text.casefold()
    return any(s in low for s in STOCK_HALLUCINATIONS)
