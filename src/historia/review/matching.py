"""Text matching for glossary suggestions: folding, tokens, French-ish phonetics.

Matching forms are internal only: they decide *what to show a reviewer*, never
what the transcript says (ADR 0010).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

#: French elisions that glue onto the next word: "d'Anastasia" -> "Anastasia".
ELISIONS = ("l'", "d'", "j'", "qu'", "n'", "s'", "t'", "m'", "c'", "jusqu'", "lorsqu'", "puisqu'")
_WORD = re.compile(r"[\w'’-]+", re.UNICODE)
_EDGE = "-'’"


def fold(text: str) -> str:
    """Case- and accent-insensitive form: 'Sérine' -> 'serine'."""
    decomposed = unicodedata.normalize("NFKD", text.casefold().replace("’", "'"))
    return "".join(c for c in decomposed if not unicodedata.combining(c))


@dataclass(frozen=True)
class Token:
    text: str  # as written, without elision prefix or edge punctuation
    start: int  # character offsets in the line text
    end: int

    @property
    def folded(self) -> str:
        return fold(self.text)

    @property
    def capitalized(self) -> bool:
        return self.text[:1].isupper()


def tokens(text: str) -> list[Token]:
    out = []
    for m in _WORD.finditer(text):
        word, start = m.group(), m.start()
        low = word.casefold().replace("’", "'")
        for prefix in ELISIONS:
            if low.startswith(prefix) and len(word) > len(prefix):
                word, start = word[len(prefix) :], start + len(prefix)
                break
        stripped = word.strip(_EDGE)
        if not stripped:
            continue
        start += word.index(stripped)
        out.append(Token(stripped, start, start + len(stripped)))
    return out


def phrase_matches(text: str, phrase: str) -> list[tuple[int, int]]:
    """Character spans where the (multi-word) ``phrase`` occurs as whole tokens,
    compared in folded form."""
    target = [fold(t.text) for t in tokens(phrase)]
    if not target:
        return []
    toks = tokens(text)
    spans = []
    n = len(target)
    for i in range(len(toks) - n + 1):
        if [t.folded for t in toks[i : i + n]] == target:
            spans.append((toks[i].start, toks[i + n - 1].end))
    return spans


def replace_span(text: str, span: tuple[int, int], replacement: str) -> str:
    return text[: span[0]] + replacement + text[span[1] :]


def changed_phrases(before: str, after: str) -> list[tuple[str, str]]:
    """Token runs a correction replaced: [("Sérine", "Seryn"), ("Tech", "Tech Tina")].

    Pure insertions next to a kept word are reported with that word, so "Tech" ->
    "Tech Tina" reads as one change.
    """
    a, b = tokens(before), tokens(after)
    fa, fb = [t.text for t in a], [t.text for t in b]
    out = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, fa, fb, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if op == "insert":
            if i1 > 0 and fb[j1 - 1 : j1] == fa[i1 - 1 : i1]:
                i1, j1 = i1 - 1, j1 - 1
            elif i1 < len(fa):
                i2, j2 = i1 + 1, j2 + 1
            else:
                continue
        old = " ".join(fa[i1:i2])
        new = " ".join(fb[j1:j2])
        if old != new:
            out.append((old, new))
    return out


def looks_like_name(phrase: str) -> bool:
    """A capitalized word that is not just a sentence start is a name candidate."""
    toks = tokens(phrase)
    return bool(toks) and all(t.capitalized or t.text.isdigit() for t in toks)


# -- French-oriented phonetic key (for clustering candidate spellings only) -------------

_RULES = [
    (r"ph", "f"),
    (r"qu", "k"),
    (r"gu(?=[eiy])", "g"),
    (r"g(?=[eiy])", "j"),
    (r"c(?=[eiy])", "s"),
    (r"ck|c|q", "k"),
    (r"w", "v"),
    (r"y", "i"),
    (r"eau|au", "o"),
    (r"ou", "u"),
    (r"ei|ai", "e"),
    (r"(?<=[aeiou])s(?=[aeiou])", "z"),
    (r"h", ""),
    (r"x", "ks"),
]


def phonetic(word: str) -> str:
    """A rough French pronunciation key: 'Wugim', 'Vouguim', 'Vugim' -> 'vujim'.

    Deliberately crude: it only groups candidate spellings for a human to check.
    """
    s = re.sub(r"[^a-z]", "", fold(word))
    for pattern, repl in _RULES:
        s = re.sub(pattern, repl, s)
    s = re.sub(r"(.)\1+", r"\1", s)  # double letters
    s = re.sub(r"(?<=.)[e]$", "", s)  # final mute e
    s = re.sub(r"(?<=..)[stdx]$", "", s)  # final mute consonant
    return s


def similarity(a: str, b: str) -> float:
    """0..1 similarity of two spellings, by folded form and phonetic key."""
    fa, fb = fold(a), fold(b)
    pa, pb = phonetic(a), phonetic(b)
    return max(
        SequenceMatcher(None, fa, fb, autojunk=False).ratio(),
        SequenceMatcher(None, pa, pb, autojunk=False).ratio() if pa and pb else 0.0,
    )


# -- fitting a correction to the words it replaces ---------------------------------------

EXTEND_MIN = 0.7  # a neighbouring word joins the span only if the result is this close
EXTEND_GAIN = 0.1  # ...and closer than the single word by this much


def span_score(toks: list[Token], target: str) -> float:
    """How close a run of heard words sounds to ``target`` (0..1)."""
    target_toks = tokens(target)
    if not toks or not target_toks:
        return 0.0
    heard = "".join(t.folded for t in toks)
    want = "".join(t.folded for t in target_toks)
    heard_ph = "".join(phonetic(t.text) for t in toks)
    want_ph = "".join(phonetic(t.text) for t in target_toks)
    return max(
        SequenceMatcher(None, heard, want, autojunk=False).ratio(),
        SequenceMatcher(None, heard_ph, want_ph, autojunk=False).ratio()
        if heard_ph and want_ph
        else 0.0,
    )


def fit_span(text: str, start: int, end: int, target: str) -> tuple[int, int]:
    """The span of ``text`` to replace with ``target``, starting from the heard word
    at ``[start, end)``: a neighbouring word joins it when the joined words sound
    clearly more like the target ("vous guip" -> "Vugim")."""
    toks = tokens(text)
    inside = [i for i, t in enumerate(toks) if t.start >= start and t.end <= end]
    if not inside:
        return start, end
    lo, hi = inside[0], inside[-1]
    best, best_score = (start, end), span_score(toks[lo : hi + 1], target)
    for a, b in ((lo - 1, hi), (lo, hi + 1), (lo - 1, hi + 1)):
        if a < 0 or b >= len(toks):
            continue
        score = span_score(toks[a : b + 1], target)
        if score >= EXTEND_MIN and score > best_score + EXTEND_GAIN:
            best, best_score = (toks[a].start, toks[b].end), score
    return best
