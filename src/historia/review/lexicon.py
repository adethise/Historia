"""Is a word ordinary French or English? (ADR 0010, noun pass)

Proper nouns of a campaign (Vugim, tatzlwyrm) and their mishearings (Wugim,
tetsuwirm, guip) are mostly words no dictionary knows. A word-frequency list
(wordfreq, bundled data, no network) tells them apart from ordinary words, so the
review can ask about them first. It only decides what to *ask*, never what the
transcript says.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache

from wordfreq import zipf_frequency

#: A word at least this frequent (Zipf scale: 3 = once per million words) in one of
#: the languages is ordinary. Measured on the real session: below 1.5 are mostly
#: names and mishearings, plus a few rare real words.
ORDINARY_ZIPF = 1.5
DEFAULT_LANGUAGES = ("fr", "en")
MIN_LETTERS = 3


@lru_cache(maxsize=100_000)
def _zipf(word: str, language: str) -> float:
    return zipf_frequency(word, language)


def normalize(word: str) -> str:
    return word.casefold().replace("’", "'").strip("-'")


def is_ordinary(word: str, languages: Iterable[str] = DEFAULT_LANGUAGES) -> bool:
    """True for a word found in the frequency lists, a number, or a very short word."""
    w = normalize(word)
    letters = sum(c.isalpha() for c in w)
    if letters < MIN_LETTERS or any(c.isdigit() for c in w):
        return True
    return any(_zipf(w, lang) >= ORDINARY_ZIPF for lang in languages)


def frequency(word: str, languages: Iterable[str] = DEFAULT_LANGUAGES) -> float:
    """Highest Zipf frequency of ``word`` in the languages (0 if unknown)."""
    w = normalize(word)
    return max((_zipf(w, lang) for lang in languages), default=0.0)


def languages_for(codes: Iterable[str | None]) -> tuple[str, ...]:
    """The session's STT languages plus English (players mix in English terms)."""
    out = [c for c in dict.fromkeys(codes) if c]
    if "en" not in out:
        out.append("en")
    return tuple(out) or DEFAULT_LANGUAGES
