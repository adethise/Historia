"""The effective transcript as classification input (ADR 0014, 0015).

Reads the review, never an exported file: an export can lag behind the corrections.
"""

from __future__ import annotations

from historia.review.glossary import Glossary
from historia.review.session import ReviewSession
from historia.skills.classify.prompt import GlossaryTerm
from historia.skills.classify.windows import SourceLine


def source_lines(review: ReviewSession, agreed: set[str]) -> list[SourceLine]:
    """Lines in effect, without the excluded ones.

    A line is withheld unless its speaker agreed to send text. If it was heard on
    someone else's microphone, that person must have agreed too."""
    owner = {t["id"]: t["participant_id"] for t in review.manifest.get("tracks", [])}
    out = []
    for x in review.lines(include_excluded=False):
        allowed = x.participant_id in agreed and owner.get(x.track_id) in agreed
        out.append(
            SourceLine(
                id=x.id,
                participant_id=x.participant_id,
                start_ns=x.start_offset_ns,
                end_ns=x.end_offset_ns,
                text=x.text if allowed else "",
                overlaps=bool(x.base.get("overlaps_with")),
                unclear=x.unclear is not None,
                withheld=not allowed,
            )
        )
    return out


def glossary_terms(glossary: Glossary | None) -> list[GlossaryTerm]:
    """Canonical spellings with the misheard forms that are not also ordinary words."""
    if glossary is None:
        return []
    terms = [
        GlossaryTerm(
            e.canonical,
            tuple(sorted(v.spelling for v in e.variants.values() if not v.ambiguous)),
        )
        for e in glossary.active_entries()
    ]
    return sorted(terms, key=lambda t: t.canonical)
