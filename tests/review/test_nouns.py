"""The noun pass: proper nouns the STT does not know (user review, 2026-11-22).

Guards: a misheard name heard once never offered (Bielda, tetsuwirm, guip),
capitalized everyday words offered as names, a name heard as two words fixed only
in part ("vous guip" -> "vous Vugim"), and a careless Apply rewriting ordinary or
merely similar words.
"""

from pathlib import Path

from historia.core.clock import FakeClock
from historia.review.glossary import open_glossary
from historia.review.lexicon import is_ordinary
from historia.review.matching import fit_span, span_bound, span_score, tokens
from historia.review.session import ReviewSession
from historia.review.suggestions import (
    SIMILAR,
    apply_cluster,
    dismiss_clusters,
    name_clusters,
    occurrences,
)
from tests.support.review import assert_evidence_unchanged, evidence_hashes, scripted_session

ME = "Ana"

SCRIPT = [
    ("Alice", "ça vient de Bielda les amis"),
    ("Bob", "un tetsuwirm qui apparaît dans la région"),
    ("Alice", "on retourne voir vous guip demain"),
    ("Bob", "le Gros Regret de Vugim est loin"),
    ("Alice", "alors Je pense que oui"),
    ("Bob", "Tristian et Tristan sont attristants"),
    ("Alice", "on parle à Vugim et à Wugim"),
]


def _world(tmp_path: Path):
    chronicle, vault = scripted_session(tmp_path, SCRIPT)
    glossary, _ = open_glossary(chronicle, FakeClock(), tmp_path / "appdata")
    return chronicle, vault, glossary


def _card(clusters, spelling):
    return next(c for c in clusters if spelling in c.spellings)


def test_lexicon_knows_ordinary_words_not_campaign_names() -> None:
    for word in ("dangereux", "cauchemars", "l'esclavage", "shooter", "Anastasia", "là-dessus"):
        assert is_ordinary(word), word
    for word in ("tetsuwirm", "guip", "Bielda", "Vugim", "tatzlwyrm", "Séphichana"):
        assert not is_ordinary(word), word


def test_unknown_words_heard_once_are_offered(tmp_path: Path) -> None:
    _, vault, g = _world(tmp_path)
    with ReviewSession(vault, FakeClock(), write=False) as r:
        clusters = name_clusters(r, g)
        for spelling in ("Bielda", "tetsuwirm", "guip"):
            card = _card(clusters, spelling)
            assert card.unknown and all(o.preselected for o in card.occurrences)
        assert not any("Je" in c.spellings for c in clusters)  # Whisper's capital


def test_a_name_heard_as_two_words_is_fixed_as_a_whole(tmp_path: Path) -> None:
    _, vault, g = _world(tmp_path)
    before = evidence_hashes(vault)
    with ReviewSession(vault, FakeClock()) as r:
        vugim = _card(name_clusters(r, g), "Vugim")
        apply_cluster(r, g, vugim, "Vugim", vugim.occurrences, ME)
        card = _card(name_clusters(r, g), "guip")
        assert card.suggested_canonical(g) == "Vugim"  # sounds like it, with "vous"
        apply_cluster(r, g, card, "Vugim", card.occurrences, ME)
        texts = [x.text for x in r.lines()]
        assert "on retourne voir Vugim demain" in texts
        assert "on parle à Vugim et à Vugim" in texts
    entry = g.find_canonical("Vugim")
    assert {v.spelling for v in entry.variants.values()} >= {"vous guip", "Wugim"}
    assert_evidence_unchanged(vault, before)


def test_similar_two_word_reading_is_offered_unticked(tmp_path: Path) -> None:
    chronicle, vault = scripted_session(tmp_path, [("Alice", "on dort chez vous guipe ce soir")])
    g, _ = open_glossary(chronicle, FakeClock(), tmp_path / "appdata")
    eid = g.add_entry("Vugim", ME, variants=["vous guip"])
    with ReviewSession(vault, FakeClock(), write=False) as r:
        found = occurrences(r, g, g.entries[eid])
    (o,) = [o for o in found if o.generator == SIMILAR]
    assert o.found == "vous guipe" and not o.preselected


def test_only_close_spellings_start_ticked(tmp_path: Path) -> None:
    _, vault, g = _world(tmp_path)
    with ReviewSession(vault, FakeClock(), write=False) as r:
        card = _card(name_clusters(r, g), "Tristian")
    ticked = {o.found for o in card.occurrences if o.preselected}
    assert {"Tristian", "Tristan"} <= ticked
    assert "attristants" not in ticked  # an ordinary word that merely looks alike


def test_span_fitting_keeps_ordinary_neighbours() -> None:
    text = "le Gros Regret de Wugim est loin"
    s = text.index("Wugim")
    assert text[slice(*fit_span(text, s, s + 5, "Vugim"))] == "Wugim"
    text = "un tetsuwirm qui"
    s = text.index("tetsuwirm")
    assert text[slice(*fit_span(text, s, s + 9, "tatzlwyrm"))] == "tetsuwirm"


def test_span_bound_never_underestimates_the_fitted_score() -> None:
    """The glossary hint skips a target when this bound is below its threshold, so
    the bound must hold for whatever span fit_span picks, or a hint would be lost."""
    texts = [
        "et vous guip attaque",
        "le Gros Regret de Wugim est loin",
        "un tetsuwirm qui arrive",
        "Bielda a dit qu'on part",
        "d'Anastasia et de Séphichana",
        "guim",
    ]
    targets = ["Vugim", "tatzlwyrm", "Bielna", "Anastasia", "Tech Tina", "Séphichana", "X"]
    for text in texts:
        for tok in tokens(text):
            for target in targets:
                start, end = fit_span(text, tok.start, tok.end, target)
                score = span_score(tokens(text[start:end]), target)
                assert span_bound(text, tok.start, tok.end, target) >= score - 1e-12


ODD_SCRIPT = [
    ("Alice", "ni Arim ni Jaetal ce soir"),
    ("Bob", "tu es attirément tenu par un gros pignon"),
    ("Alice", "une couleuration elle est consommable"),
    ("Bob", "Champignonesque."),
    ("Alice", "on retourne voir vous guip demain"),
    ("Bob", "allons voir Vugim"),
]


def test_odd_words_heard_once_are_kept_apart_from_likely_names(tmp_path: Path) -> None:
    """User request (2026-11-22): one-off words should not each need a decision.
    Names heard once are mostly capitalized mid-sentence; misheard ordinary words
    are lowercase. Both stay offered; only the first count as names."""
    chronicle, vault = scripted_session(tmp_path, ODD_SCRIPT)
    g, _ = open_glossary(chronicle, FakeClock(), tmp_path / "appdata")
    g.add_entry("Vugim", ME)
    with ReviewSession(vault, FakeClock(), write=False) as r:
        clusters = name_clusters(r, g)
        likely = {s for c in clusters if c.likely for s in c.spellings}
        odd = {s for c in clusters if not c.likely for s in c.spellings}
        assert {"Arim", "Jaetal", "guip"} <= likely  # mid-sentence capitals; a glossary match
        assert {"attirément", "couleuration", "Champignonesque"} <= odd  # sentence start
        flags = [c.likely for c in clusters]
        assert flags == sorted(flags, reverse=True)  # likely names first


def test_odd_words_are_cleared_in_one_write_without_touching_the_text(tmp_path: Path) -> None:
    chronicle, vault = scripted_session(tmp_path, ODD_SCRIPT)
    g, _ = open_glossary(chronicle, FakeClock(), tmp_path / "appdata")
    evidence = evidence_hashes(vault)
    writes = []
    real_write = g._write
    g._write = lambda events: (writes.append(len(events)), real_write(events))[1]
    with ReviewSession(vault, FakeClock()) as r:
        before = [x.text for x in r.lines()]
        odd = [c for c in name_clusters(r, g) if not c.likely]
        assert len(odd) >= 3
        revision = r.revision
        dismiss_clusters(r, g, odd, ME)
        assert writes == [len({s.casefold() for c in odd for s in c.spellings})]
        assert r.revision == revision + len(odd)
        assert [x.text for x in r.lines()] == before
        assert not [c for c in name_clusters(r, g) if not c.likely]
    assert g.is_rejected("attirément", None)
    assert_evidence_unchanged(vault, evidence)
