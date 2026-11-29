"""Glossary-based suggestions, occurrence lists, and name clusters (ADR 0010).

Suggestions are hypotheses. Nothing here writes transcript text by itself:

- ``occurrences`` lists where a glossary entry's known variants (and, optionally,
  similar spellings) appear. Exact, unambiguous variants start *ticked*; ambiguous
  variants (also ordinary words) and similar spellings start *unticked*.
- ``name_clusters`` groups name-like spellings before any glossary exists, for one
  reviewer decision per name.
- ``apply_occurrences`` / ``apply_cluster`` turn the occurrences a reviewer ticked
  into one text correction per line (one batch), replacing only the ticked token
  spans, and record the glossary knowledge with its origin.

Generators are versioned; an accepted suggestion's correction records generator,
version, and glossary revision in its ``origin``.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from typing import Any

from historia.core.ids import new_id
from historia.review.glossary import Entry, Glossary
from historia.review.lexicon import frequency, is_ordinary, languages_for
from historia.review.matching import (
    Token,
    fit_span,
    fold,
    phrase_matches,
    similarity,
    span_bound,
    span_score,
    tokens,
)
from historia.review.session import ReviewError, ReviewSession

KNOWN = "known-variant@1"
SIMILAR = "similar-spelling@2"  # 2: also two-word windows with an unknown word
CLUSTER = "name-cluster@2"  # 2: unknown words (not French/English) are candidates
SIMILARITY = 0.75
PRESELECT_SIMILARITY = 0.8  # a card ticks a spelling only if it is this close to the name
FUNCTION_WORD_ZIPF = 5.0  # "Je", "Le": never a name, however Whisper capitalizes them
MIN_SIMILAR_LEN = 4
SENTENCE_END = '.!?…:"«»'


@dataclass(frozen=True)
class Occurrence:
    line_id: str
    start: int  # character span in the line's effective text
    end: int
    found: str
    proposed: str  # canonical spelling (empty for an unassigned cluster)
    entry_id: str | None
    generator: str
    ambiguous: bool
    preselected: bool

    @property
    def key(self) -> str:
        """Stable id for dismissing this suggestion."""
        return f"{self.generator}|{self.line_id}|{self.start}|{fold(self.found)}|{self.entry_id}"


def _visible(review: ReviewSession):
    return review.lines(include_excluded=False)


def session_languages(review: ReviewSession) -> tuple[str, ...]:
    return languages_for(line.base.get("language") for line in review.state.lines.values())


def ordinary_phrase(text: str, languages: tuple[str, ...] | None = None) -> bool:
    """Every word of ``text`` is an ordinary word (so a match may be meant literally)."""
    toks = tokens(text)
    return bool(toks) and all(
        is_ordinary(t.text, languages) if languages else is_ordinary(t.text) for t in toks
    )


def misheard_form_is_ambiguous(found: str, languages: tuple[str, ...] | None = None) -> bool:
    """A misheard form written in lowercase and made of ordinary words ("marathon")
    is probably also meant literally elsewhere; "guip" or "Maratha" is not."""
    return not found[:1].isupper() and ordinary_phrase(found, languages)


def occurrences(
    review: ReviewSession,
    glossary: Glossary,
    entry: Entry,
    *,
    spellings: list[str] | None = None,
    include_similar: bool = True,
) -> list[Occurrence]:
    """Where ``entry`` may have been misheard in this session.

    ``spellings`` limits the search to those known variants (e.g. the one just
    corrected); otherwise every recorded variant is searched.
    """
    variants = [
        v
        for k, v in entry.variants.items()
        if spellings is None or k in {fold(s) for s in spellings}
    ]
    canonical_fold = fold(entry.canonical)
    dismissed = review.state.dismissed
    langs = session_languages(review)
    out: list[Occurrence] = []
    for line in _visible(review):
        # The full canonical name is claimed first, so "Tech" inside "Tech Tina" is
        # never offered as a misheard "Tech".
        taken: list[tuple[int, int]] = list(phrase_matches(line.text, entry.canonical))
        for v in sorted(variants, key=lambda v: -len(v.spelling)):  # longest first
            if glossary.is_rejected(v.spelling, entry.id):
                continue
            for start, end in phrase_matches(line.text, v.spelling):
                if any(start < b and a < end for a, b in taken):
                    continue
                taken.append((start, end))
                found = line.text[start:end]
                # A lowercase match of a capitalized variant is probably the ordinary
                # word ("la sérine" vs "Sérine"): ambiguous, never ticked.
                ambiguous = v.ambiguous or (v.spelling[:1].isupper() and not found[:1].isupper())
                out.append(
                    Occurrence(
                        line.id,
                        start,
                        end,
                        found,
                        entry.canonical,
                        entry.id,
                        KNOWN,
                        ambiguous,
                        preselected=not ambiguous,
                    )
                )
        if not include_similar:
            continue
        known = {k for k in entry.variants} | {canonical_fold}
        toks = tokens(line.text)
        targets = [entry.canonical] + [v.spelling for v in entry.variants.values()]
        for a, b in zip(toks, toks[1:], strict=False):
            # Two heard words for one name ("vous guip" for "Vugim"): only when one
            # of them is not an ordinary word, so ordinary phrases are not offered.
            if any(a.start < y and x < b.end for x, y in taken):
                continue
            if is_ordinary(a.text, langs) and is_ordinary(b.text, langs):
                continue
            pair = line.text[a.start : b.end]
            if fold(pair) in known or glossary.is_rejected(pair, entry.id):
                continue
            single = max(span_score([t], x) for t in (a, b) for x in targets)
            score = max(span_score([a, b], x) for x in targets)
            if score >= SIMILARITY and score > single + 0.1:
                taken.append((a.start, b.end))
                out.append(
                    Occurrence(
                        line.id,
                        a.start,
                        b.end,
                        pair,
                        entry.canonical,
                        entry.id,
                        SIMILAR,
                        ambiguous=False,
                        preselected=False,
                    )
                )
        for tok in toks:
            if len(tok.folded) < MIN_SIMILAR_LEN or tok.folded in known:
                continue
            if any(tok.start < b and a < tok.end for a, b in taken):
                continue
            if glossary.is_rejected(tok.text, entry.id):
                continue
            score = max(
                [similarity(tok.text, entry.canonical)]
                + [similarity(tok.text, v.spelling) for v in entry.variants.values()]
            )
            if score >= SIMILARITY:
                out.append(
                    Occurrence(
                        line.id,
                        tok.start,
                        tok.end,
                        tok.text,
                        entry.canonical,
                        entry.id,
                        SIMILAR,
                        ambiguous=not tok.capitalized,
                        preselected=False,
                    )
                )
    return [o for o in out if o.key not in dismissed]


def known_variant_suggestions(review: ReviewSession, glossary: Glossary) -> list[Occurrence]:
    """The Suggestions queue: unambiguous known-variant occurrences of every active
    entry. Ambiguous ones appear only in an entry's occurrence list, unticked."""
    out = []
    for entry in glossary.active_entries():
        found = occurrences(review, glossary, entry, include_similar=False)
        out += [o for o in found if o.preselected]
    return sorted(out, key=lambda o: (review.line(o.line_id).start_offset_ns, o.start))


@dataclass(frozen=True)
class Applied:
    """What a bulk correction did."""

    batch_id: str | None  # None if no line changed
    #: Lines left as they are because their text changed since the list was made
    #: (the reviewer edited one in the meantime). Refreshing lists them again.
    skipped: tuple[str, ...] = ()


def plan_corrections(
    review: ReviewSession, chosen: list[Occurrence]
) -> tuple[dict[str, str], tuple[str, ...]]:
    """``(line id -> new text, skipped line ids)`` for the chosen occurrences.

    Occurrences that overlap in one line are one place in the transcript: a two-word
    name ("Noc Noc" for "Nok-Nok") fitted from each of its words gives the same span
    twice. The longest span is kept, the others dropped. For a name of several parts,
    ticked words next to each other (only spaces between) are its parts heard one by
    one ("knock knock"): they are replaced once, as a whole, up to one word per part.
    A line whose text no longer matches the list is skipped as a whole; the other
    lines are unaffected.
    """
    by_line: dict[str, list[Occurrence]] = {}
    for o in chosen:
        if o.proposed and o.found != o.proposed:
            by_line.setdefault(o.line_id, []).append(o)
    changes: dict[str, str] = {}
    skipped: list[str] = []
    for line_id, occ in by_line.items():
        kept: list[Occurrence] = []
        for o in sorted(occ, key=lambda o: (o.start - o.end, o.start)):  # longest first
            if not any(o.start < k.end and k.start < o.end for k in kept):
                kept.append(o)
        text = review.line(line_id).text
        if any(text[o.start : o.end] != o.found for o in kept):
            skipped.append(line_id)
            continue
        for start, end, proposed in reversed(_name_runs(text, kept)):
            text = text[:start] + proposed + text[end:]
        changes[line_id] = text
    return changes, tuple(skipped)


def _name_runs(text: str, kept: list[Occurrence]) -> list[tuple[int, int, str]]:
    """``(start, end, proposed)`` spans to replace, in order: adjacent occurrences of a
    name with several parts joined, at most one occurrence per part."""
    runs: list[tuple[int, int, str, int]] = []  # start, end, proposed, occurrences
    for o in sorted(kept, key=lambda o: o.start):
        if runs:
            start, end, proposed, n = runs[-1]
            gap = text[end : o.start]
            if o.proposed == proposed and n < _parts(proposed) and (gap == "" or gap.isspace()):
                runs[-1] = (start, o.end, proposed, n + 1)
                continue
        runs.append((o.start, o.end, o.proposed, 1))
    return [(start, end, proposed) for start, end, proposed, _ in runs]


def _parts(name: str) -> int:
    """Words in a name, a hyphen counting as a break: "Nok-Nok" and "Tech Tina" are 2."""
    return len([p for p in re.split(r"[\s\-‐‑]+", name) if p])


def apply_occurrences(
    review: ReviewSession,
    chosen: list[Occurrence],
    author: str,
    *,
    reason: str | None = None,
    origin: dict[str, Any] | None = None,
    batch_id: str | None = None,
) -> Applied:
    """Replace exactly the chosen token spans, one correction per line, one batch.

    A line that changed since the occurrences were listed is left as it is and
    reported in ``skipped``; the other lines are corrected.
    """
    changes, skipped = plan_corrections(review, chosen)
    if not changes:
        return Applied(None, skipped)
    first = chosen[0]
    batch = review.correct_texts(
        changes,
        author,
        reason=reason or f"glossary: → {first.proposed}",
        origin=origin or {"type": "bulk", "generator": first.generator},
        batch_id=batch_id,
    )
    return Applied(batch, skipped)


# -- name clusters ------------------------------------------------------------------------


@dataclass
class Cluster:
    key: str
    spellings: Counter = field(default_factory=Counter)  # as written -> count
    occurrences: list[Occurrence] = field(default_factory=list)
    entry_id: str | None = None  # an existing glossary entry this matches
    unknown: set[str] = field(default_factory=set)  # folded spellings no dictionary knows
    hint: str | None = None  # a glossary name it sounds like, with a neighbouring word
    #: Worth a card of its own: heard more than once, capitalized mid-sentence, or
    #: matching a glossary name. Otherwise an "odd word": lowercase and heard once,
    #: mostly an ordinary word misheard, cleared in one pass.
    likely: bool = True

    @property
    def total(self) -> int:
        return sum(self.spellings.values())

    @property
    def capitalized(self) -> int:
        """Occurrences written with a capital: names are mostly capitalized, ordinary
        words that Whisper capitalized once are mostly not."""
        return sum(n for s, n in self.spellings.items() if s[:1].isupper())

    def suggested_canonical(self, glossary: Glossary) -> str:
        if self.entry_id and self.entry_id in glossary.entries:
            return glossary.entries[self.entry_id].canonical
        if self.hint:
            return self.hint
        capitalized = [s for s, _ in self.spellings.most_common() if s[:1].isupper()]
        return (capitalized or [self.spellings.most_common(1)[0][0]])[0]


def _sentence_initial(text: str, tok: Token) -> bool:
    before = text[: tok.start].rstrip()
    return not before or before[-1] in SENTENCE_END


def _acronym(word: str) -> bool:
    return word.isupper() and len(word) <= 4


def name_clusters(review: ReviewSession, glossary: Glossary) -> list[Cluster]:
    """Groups of spellings that may be one proper noun, most useful first.

    A spelling is a candidate if no French or English dictionary knows it
    ("tetsuwirm", "guip", "Bielda"), if it is a known glossary spelling, or if it is
    an ordinary word that is written capitalized mid-sentence at least as often as
    in lowercase ("Scorn", "Valérie"). Whisper capitalizes the start of each
    decoded stretch, which can fall mid-line, so frequent words ("Je", "Le") never
    count by their capital alone. All occurrences of a candidate, any case, join
    its cluster. Spellings rejected as "not a name" are skipped everywhere.

    A card is offered if it has an unknown spelling (even heard once), or at least
    two spellings that differ beyond case. A correctly heard ordinary-word name
    ("Octavia" every time) needs no fixing, so it gets no card. Larger cards come
    first.

    An occurrence starts ticked only if it is capitalized or unknown *and* close to
    the suggested name (or already one of its known spellings).

    A card heard once, in lowercase or only capitalized at a sentence start, and
    matching no glossary name is an "odd word" (``likely`` False). On the first real
    session these were 89 of 152 cards, nearly all misheard ordinary words
    ("attirément", "couleuration"); names heard once were mostly capitalized
    mid-sentence ("Jaetal", "Arim"). Likely names come first.
    """
    lines = _visible(review)
    langs = session_languages(review)
    unknown: set[str] = set()
    seen: dict[str, list[tuple[str, Token]]] = {}
    name_like: set[str] = set()
    known: dict[str, str] = {}  # folded spelling -> entry id
    for e in glossary.active_entries():
        known[fold(e.canonical)] = e.id
        for k in e.variants:
            known[k] = e.id
    capital_mid: Counter = Counter()
    lowercase: Counter = Counter()
    mid_tokens: set[tuple[str, int]] = set()  # (line id, start) capitalized mid-sentence
    checked: set[str] = set()
    for line in lines:
        for tok in tokens(line.text):
            f = tok.folded
            seen.setdefault(f, []).append((line.id, tok))
            if f in known:
                name_like.add(f)
            if tok.text not in checked:
                checked.add(tok.text)
                if not _acronym(tok.text) and not is_ordinary(tok.text, langs):
                    unknown.add(f)
                    name_like.add(f)
            if not tok.capitalized:
                lowercase[f] += 1
            elif not _acronym(tok.text) and not _sentence_initial(line.text, tok):
                capital_mid[f] += 1
                mid_tokens.add((line.id, tok.start))
    for f, n in capital_mid.items():
        if n >= lowercase[f] and frequency(f, langs) < FUNCTION_WORD_ZIPF:
            name_like.add(f)
    forms = [f for f in name_like if not glossary.is_rejected(f, None)]
    # Known glossary spellings seed clusters first, so a spelling rejected for an
    # entry is checked against that entry before it can join its cluster.
    forms.sort(key=lambda f: (f not in known, -len(seen[f]), f))
    clusters: list[Cluster] = []
    heads: list[tuple[Cluster, str]] = []
    for f in forms:
        target = None
        if f in known:
            target = next((c for c in clusters if c.entry_id == known[f]), None)
        if target is None:
            for c, head in heads:
                if c.entry_id and f in known and known[f] != c.entry_id:
                    continue
                if similarity(f, head) >= SIMILARITY and not glossary.is_rejected(f, c.entry_id):
                    target = c
                    break
        if target is None:
            target = Cluster(key=f"{CLUSTER}|{f}", entry_id=known.get(f))
            clusters.append(target)
            heads.append((target, f))
        elif target.entry_id is None and f in known:
            target.entry_id = known[f]
        if f in unknown:
            target.unknown.add(f)
        for line_id, tok in seen[f]:
            target.spellings[tok.text] += 1
            likely = tok.capitalized or f in unknown
            target.occurrences.append(
                Occurrence(
                    line_id,
                    tok.start,
                    tok.end,
                    tok.text,
                    "",
                    target.entry_id,
                    CLUSTER,
                    ambiguous=not likely,
                    preselected=likely,
                )
            )
    out = []
    for c in clusters:
        canonical = c.suggested_canonical(glossary)
        if c.entry_id:
            # A known name: worth a card only if some spelling still differs from it.
            if all(fold(s) == fold(canonical) for s in c.spellings):
                continue
        elif not c.unknown and len({fold(s) for s in c.spellings}) < 2:
            continue
        if f"cluster-dismissed|{c.key}" in review.state.dismissed:
            continue
        if not c.entry_id and c.unknown:
            c.hint = _glossary_hint(review, glossary, c)
        _preselect(c, glossary, unknown)
        c.likely = bool(
            c.total > 1
            or c.entry_id
            or c.hint
            or any((o.line_id, o.start) in mid_tokens for o in c.occurrences)
        )
        out.append(c)
    # Likely names first, then most occurrences: fixing those helps most.
    out.sort(key=lambda c: (not c.likely, -c.total, -len({fold(s) for s in c.spellings})))
    return out


def _preselect(c: Cluster, glossary: Glossary, unknown: set[str]) -> None:
    """Tick only occurrences that are likely this name: capitalized or unknown, and
    either a known spelling of it or close to the suggested name."""
    name = c.suggested_canonical(glossary)
    entry = glossary.entries.get(c.entry_id) if c.entry_id else None
    spellings = {fold(name)} | (set(entry.variants) if entry else set())

    def is_close(s: str) -> bool:
        if fold(s) in spellings:
            return True
        if c.hint and fold(s) in unknown:
            return True  # it already sounded like that name, with its neighbour
        if s[:1].isupper():
            return similarity(s, name) >= PRESELECT_SIMILARITY
        # A lowercase word must also be *spelled* close, not only sound close:
        # "guim" is Vugim, "attristants" is a word.
        spelled = SequenceMatcher(None, fold(s), fold(name), autojunk=False).ratio()
        return spelled >= PRESELECT_SIMILARITY

    close = {s: is_close(s) for s in c.spellings}
    c.occurrences = [
        replace(
            o,
            preselected=(o.found[:1].isupper() or fold(o.found) in unknown) and close[o.found],
            ambiguous=not (o.found[:1].isupper() or fold(o.found) in unknown),
        )
        for o in c.occurrences
    ]


def _glossary_hint(review: ReviewSession, glossary: Glossary, cluster: Cluster) -> str | None:
    """A glossary name an unknown spelling sounds like, alone or with the word next
    to it ("guip" in "vous guip" -> "Vugim")."""
    best, best_score = None, SIMILARITY
    for o in cluster.occurrences[:5]:
        text = review.line(o.line_id).text
        for entry in glossary.active_entries():
            if glossary.is_rejected(o.found, entry.id):
                continue
            for target in [entry.canonical, *(v.spelling for v in entry.variants.values())]:
                if span_bound(text, o.start, o.end, target) < best_score:
                    continue  # cannot sound close enough, whatever span fits
                start, end = fit_span(text, o.start, o.end, target)
                score = span_score(tokens(text[start:end]), target)
                if score >= best_score:
                    best, best_score = entry.canonical, score
    return best


def fitted(review: ReviewSession, occurrence: Occurrence, canonical: str) -> Occurrence:
    """``occurrence`` with its span fitted to ``canonical`` ("guip" -> "vous guip")."""
    text = review.line(occurrence.line_id).text
    start, end = fit_span(text, occurrence.start, occurrence.end, canonical)
    if (start, end) == (occurrence.start, occurrence.end):
        return occurrence
    return Occurrence(
        occurrence.line_id,
        start,
        end,
        text[start:end],
        occurrence.proposed,
        occurrence.entry_id,
        occurrence.generator,
        occurrence.ambiguous,
        occurrence.preselected,
    )


def apply_cluster(
    review: ReviewSession,
    glossary: Glossary,
    cluster: Cluster,
    canonical: str,
    chosen: list[Occurrence],
    author: str,
    *,
    ambiguous: set[str] | None = None,
) -> tuple[str, Applied]:
    """One reviewer decision for a cluster card. Returns ``(entry_id, applied)``.

    - The glossary gains (or reuses) the entry, with every spelling the reviewer
      kept as a variant.
    - Spellings the reviewer unticked everywhere are recorded as "not this name",
      so they are not offered again in any session.
    - Each ticked occurrence that differs from the canonical spelling becomes part
      of one correction batch.

    A read-only review is refused before the glossary is touched. Every write is
    idempotent, so a decision that fails halfway can be applied again.
    """
    if review.read_only:
        raise ReviewError("this review is open read-only (another window holds it)")
    canonical = " ".join(canonical.split())
    chosen = [fitted(review, o, canonical) for o in chosen]
    batch_id = new_id()
    origin = {
        "type": "cluster",
        "generator": CLUSTER,
        "session_id": review.vault.id,
        "stt_run_id": review.stt_run_id,
        "batch_id": batch_id,
    }
    kept = {fold(o.found) for o in chosen}
    variants = sorted({o.found for o in chosen if fold(o.found) != fold(canonical)}, key=fold)
    variants = list({fold(v): v for v in variants}.values())
    amb = {fold(a) for a in ambiguous or set()}
    entry = glossary.find_canonical(canonical)
    if entry is None:
        entry_id = glossary.add_entry(
            canonical, author, variants=variants, ambiguous=amb, origin=origin
        )
    else:
        entry_id = entry.id
        for v in variants:
            glossary.add_variant(entry_id, v, author, ambiguous=fold(v) in amb, origin=origin)
    dropped = {o.found for o in cluster.occurrences if fold(o.found) not in kept}
    for spelling in sorted({fold(s): s for s in dropped}.values()):
        if fold(spelling) != fold(canonical) and not glossary.is_rejected(spelling, entry_id):
            glossary.reject_spelling(
                spelling,
                author,
                entry_id=entry_id,
                origin=origin,
                note="unticked in a name cluster",
            )
    revision = glossary.revision
    targets = [
        Occurrence(
            o.line_id, o.start, o.end, o.found, canonical, entry_id, CLUSTER, o.ambiguous, True
        )
        for o in chosen
    ]
    applied = apply_occurrences(
        review,
        targets,
        author,
        reason=f"name: {canonical}",
        origin={
            "type": "cluster",
            "generator": CLUSTER,
            "glossary_revision": revision,
            "entry_id": entry_id,
        },
        batch_id=batch_id,
    )
    return entry_id, applied


def dismiss_cluster(
    review: ReviewSession, glossary: Glossary, cluster: Cluster, author: str
) -> None:
    """ "Not a name": every spelling in the card is recorded as not a name in the
    glossary (all sessions), and the card is dismissed in this session."""
    dismiss_clusters(review, glossary, [cluster], author)


def dismiss_clusters(
    review: ReviewSession, glossary: Glossary, clusters: list[Cluster], author: str
) -> None:
    """ "Not a name" for several cards at once (the odd-words pass): one glossary
    write and one review write, however many cards."""
    spellings = {fold(s): s for c in clusters for s in c.spellings}
    glossary.reject_spellings(
        [s for _, s in sorted(spellings.items()) if not glossary.is_rejected(s, None)],
        author,
        note="not a name (cluster card)",
        origin={"type": "cluster", "session_id": review.vault.id},
    )
    review.dismiss_many([f"cluster-dismissed|{c.key}" for c in clusters], author)
