"""Metric unit tests with hand-computed values.

Guards: judging STT changes by intuition, and an aggregate WER that hides wrong
names (a name inserted into ordinary speech must lower precision).
"""

from historia.evaluation.metrics import (
    cer,
    damage,
    edit_counts,
    name_scores,
    stock_hallucination,
    wer,
    words,
)


def test_words_keep_accents_and_elisions_unless_folded() -> None:
    assert words("Sérine, l'Ordre — ok !") == ["sérine", "l'ordre", "ok"]
    assert words("Sérine", accents=False) == ["serine"]


def test_edit_counts_and_wer() -> None:
    assert edit_counts(["a", "b", "c"], ["a", "x", "c"]) == (1, 0, 0)
    assert edit_counts(["a", "b", "c"], ["a", "c"]) == (0, 1, 0)
    assert edit_counts(["a", "c"], ["a", "b", "c"]) == (0, 0, 1)
    e = wer([("le chat dort", "le chien dort"), ("bonjour", "bonjour")])
    assert e.reference == 4 and e.substitutions == 1 and e.rate == 0.25
    assert wer([("Sérine arrive", "Serine arrive")]).rate == 0.5  # accents count
    assert wer([("Sérine arrive", "Serine arrive")], accents=False).rate == 0.0
    assert wer([]).rate is None


def test_cer_counts_characters() -> None:
    e = cer([("marata", "maratha")])
    assert e.reference == 6 and e.insertions == 1


def test_name_inserted_into_ordinary_speech_lowers_precision() -> None:
    pairs = [
        ("Seryn a raison", "Seryn a raison"),
        ("on parle sur Discord ce soir", "on parle sur Scorn ce soir"),
        ("Scorn attaque", "Corne attaque"),
    ]
    scores = {s.name: s for s in name_scores(pairs, ["Seryn", "Scorn", "Tech Tina"])}
    assert scores["Seryn"].precision == 1.0 and scores["Seryn"].recall == 1.0
    scorn = scores["Scorn"]
    assert (scorn.in_reference, scorn.in_hypothesis, scorn.hits) == (1, 1, 0)
    assert scorn.precision == 0.0 and scorn.recall == 0.0 and scorn.f1 == 0.0
    assert scores["Tech Tina"].precision is None  # never said, never heard


def test_multiword_name_and_damage() -> None:
    (tina,) = name_scores([("salut Tech Tina", "salut Tech")], ["Tech Tina"])
    assert tina.recall == 0.0 and tina.precision is None
    d = damage([("a", "le chat", "le chat."), ("b", "le chat", "le chien")])
    assert d.confirmed_lines == 2 and d.changed == 1 and d.examples == ["b"] and d.rate == 0.5


def test_stock_hallucination() -> None:
    assert stock_hallucination("Sous-titrage Société Radio-Canada")
    assert not stock_hallucination("on passe en hyperespace")
