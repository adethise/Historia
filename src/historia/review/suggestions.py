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

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from historia.core.ids import new_id
from historia.review.glossary import Entry, Glossary
from historia.review.matching import Token, fold, phrase_matches, similarity, tokens
from historia.review.session import ReviewError, ReviewSession

KNOWN = "known-variant@1"
SIMILAR = "similar-spelling@1"
CLUSTER = "name-cluster@1"
SIMILARITY = 0.75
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
        for tok in tokens(line.text):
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


def apply_occurrences(
    review: ReviewSession,
    chosen: list[Occurrence],
    author: str,
    *,
    reason: str | None = None,
    origin: dict[str, Any] | None = None,
    batch_id: str | None = None,
) -> str | None:
    """Replace exactly the chosen token spans, one correction per line, one batch.

    Refuses (writes nothing) if a line changed since the occurrences were listed.
    """
    by_line: dict[str, list[Occurrence]] = {}
    for o in chosen:
        if o.proposed and o.found != o.proposed:
            by_line.setdefault(o.line_id, []).append(o)
    changes = {}
    for line_id, occ in by_line.items():
        text = review.line(line_id).text
        for o in sorted(occ, key=lambda o: -o.start):
            if text[o.start : o.end] != o.found:
                raise ReviewError("a line changed since the list was made; refresh and retry")
            text = text[: o.start] + o.proposed + text[o.end :]
        changes[line_id] = text
    if not changes:
        return None
    first = chosen[0]
    return review.correct_texts(
        changes,
        author,
        reason=reason or f"glossary: → {first.proposed}",
        origin=origin or {"type": "bulk", "generator": first.generator},
        batch_id=batch_id,
    )


# -- name clusters ------------------------------------------------------------------------


@dataclass
class Cluster:
    key: str
    spellings: Counter = field(default_factory=Counter)  # as written -> count
    occurrences: list[Occurrence] = field(default_factory=list)
    entry_id: str | None = None  # an existing glossary entry this matches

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
        capitalized = [s for s, _ in self.spellings.most_common() if s[:1].isupper()]
        return (capitalized or [self.spellings.most_common(1)[0][0]])[0]


def _sentence_initial(text: str, tok: Token) -> bool:
    before = text[: tok.start].rstrip()
    return not before or before[-1] in SENTENCE_END


def _acronym(word: str) -> bool:
    return word.isupper() and len(word) <= 4


def name_clusters(
    review: ReviewSession, glossary: Glossary, *, min_single: int = 3
) -> list[Cluster]:
    """Groups of name-like spellings that may be one name, most useful first.

    A spelling is name-like if it is capitalized mid-sentence at least once (not a
    short acronym) or is a known glossary spelling. All its occurrences, any case,
    join the cluster. Spellings rejected as "not a name" are skipped everywhere.
    Clusters with several spellings come first; a single spelling is offered only
    if it occurs ``min_single`` times and is not already a glossary canonical.
    """
    lines = _visible(review)
    seen: dict[str, list[tuple[str, Token]]] = {}
    name_like: set[str] = set()
    known: dict[str, str] = {}  # folded spelling -> entry id
    for e in glossary.active_entries():
        known[fold(e.canonical)] = e.id
        for k in e.variants:
            known[k] = e.id
    capital_start: set[str] = set()
    lowercase: set[str] = set()
    for line in lines:
        for tok in tokens(line.text):
            f = tok.folded
            seen.setdefault(f, []).append((line.id, tok))
            if f in known:
                name_like.add(f)
            if not tok.capitalized:
                lowercase.add(f)
            elif _acronym(tok.text):
                continue
            elif _sentence_initial(line.text, tok):
                capital_start.add(f)
            else:
                name_like.add(f)
    # Whisper capitalizes every line start, so a capitalized first word is name-like
    # only if that spelling never appears in lowercase ("Donc" does, "Vugim" never).
    name_like |= capital_start - lowercase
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
        for line_id, tok in seen[f]:
            target.spellings[tok.text] += 1
            target.occurrences.append(
                Occurrence(
                    line_id,
                    tok.start,
                    tok.end,
                    tok.text,
                    "",
                    target.entry_id,
                    CLUSTER,
                    ambiguous=not tok.capitalized,
                    preselected=tok.capitalized,
                )
            )
    out = []
    for c in clusters:
        canonical = c.suggested_canonical(glossary)
        if c.entry_id:
            # A known name: worth a card only if some spelling still differs from it.
            if all(fold(s) == fold(canonical) for s in c.spellings):
                continue
        elif len(c.spellings) < 2 and c.total < min_single:
            continue
        if f"cluster-dismissed|{c.key}" in review.state.dismissed:
            continue
        out.append(c)
    # Several distinct spellings first, then by how often it is written as a name.
    out.sort(key=lambda c: (-(len({fold(s) for s in c.spellings}) > 1), -c.capitalized))
    return out


def apply_cluster(
    review: ReviewSession,
    glossary: Glossary,
    cluster: Cluster,
    canonical: str,
    kind: str,
    chosen: list[Occurrence],
    author: str,
    *,
    ambiguous: set[str] | None = None,
) -> tuple[str, str | None]:
    """One reviewer decision for a cluster card. Returns ``(entry_id, batch_id)``.

    - The glossary gains (or reuses) the entry, with every spelling the reviewer
      kept as a variant.
    - Spellings the reviewer unticked everywhere are recorded as "not this name",
      so they are not offered again in any session.
    - Each ticked occurrence that differs from the canonical spelling becomes part
      of one correction batch.
    """
    canonical = " ".join(canonical.split())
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
            canonical, kind, author, variants=variants, ambiguous=amb, origin=origin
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
    batch = apply_occurrences(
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
    return entry_id, batch


def dismiss_cluster(
    review: ReviewSession, glossary: Glossary, cluster: Cluster, author: str
) -> None:
    """ "Not a name": every spelling in the card is recorded as not a name in the
    glossary (all sessions), and the card is dismissed in this session."""
    for spelling in sorted({fold(s): s for s in cluster.spellings}.values()):
        if not glossary.is_rejected(spelling, None):
            glossary.reject_spelling(
                spelling,
                author,
                note="not a name (cluster card)",
                origin={"type": "cluster", "session_id": review.vault.id},
            )
    review.dismiss(f"cluster-dismissed|{cluster.key}", author)


# -- alternative readings from a comparison run ------------------------------------------

ALT = "alt-reading@1"


@dataclass(frozen=True)
class AltReading:
    line_id: str
    text: str
    stt_run_id: str

    @property
    def key(self) -> str:
        return f"{ALT}|{self.line_id}|{self.stt_run_id}|{fold(self.text)}"


def comparison_runs(review: ReviewSession) -> list[dict[str, Any]]:
    """Completed comparison runs (e.g. with glossary hotwords), newest last."""
    runs = review.vault.read_manifest().get("stt_runs", [])
    return [r for r in runs if r.get("purpose") == "comparison" and r.get("status") == "completed"]


def alt_readings(review: ReviewSession, run_id: str) -> dict[str, AltReading]:
    """Line id -> what the comparison run heard there, where it differs.

    Words are matched to lines by track and by the midpoint of their timestamps.
    Never applied automatically: a reviewer must choose "Use this reading".
    """
    import json

    from historia.evaluation.metrics import words as norm_words

    path = review.vault.root / "stt" / run_id / "segments.jsonl"
    if not path.exists():
        return {}
    by_track: dict[str, list[tuple[int, str]]] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        seg = json.loads(raw)
        for w in seg.get("words") or []:
            mid = (w["start_offset_ns"] + w["end_offset_ns"]) // 2
            by_track.setdefault(seg["track_id"], []).append((mid, w["text"]))
    for items in by_track.values():
        items.sort()
    dismissed = review.state.dismissed
    out = {}
    for line in review.lines(include_excluded=False):
        heard = "".join(
            t
            for mid, t in by_track.get(line.track_id, [])
            if line.start_offset_ns <= mid < line.end_offset_ns
        ).strip()
        if not heard or norm_words(heard) == norm_words(line.text):
            continue
        alt = AltReading(line.id, " ".join(heard.split()), run_id)
        if alt.key not in dismissed:
            out[line.id] = alt
    return out
