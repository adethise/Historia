"""Glossary-hint evaluation rules (docs/plans/phase-2-hint-evaluation.md).

Guards: a name taken over ordinary words that do not sound like it ("lui" ->
"Blingui"), text other than the name changing, and a sample or score that depends
on anything but the recorded seed and the reviewers' checks.
"""

from historia.evaluation.hints import (
    SAMPLE_FILE,
    Gold,
    LineCase,
    cases,
    draw,
    load_sample,
    methods,
    names_in,
    risky,
    score,
    take_names,
)

NAMES = ["Skorn", "Vugim", "Blingui", "Aube d'Or", "Séphyshana"]


def test_only_names_are_taken_and_the_rest_of_the_line_stays():
    out, swaps = take_names(
        "Scorn, tu vas où ? Il dit qu'on y va.",
        "Skorn tu vas où il dit qu'on y va",
        NAMES,
    )
    assert out == "Skorn, tu vas où ? Il dit qu'on y va."
    assert [(s.heard, s.name) for s in swaps] == [("Scorn", "Skorn")]


def test_two_heard_words_become_one_name():
    out, swaps = take_names("on veut sauver ce corne, vite", "on veut sauver Skorn vite", NAMES)
    assert out == "on veut sauver Skorn, vite"
    assert risky(swaps[0])  # ordinary French words were replaced: oversampled


def test_a_short_ordinary_word_never_becomes_a_long_name():
    out, swaps = take_names("Ça peut sauver lui, mais", "Ça peut sauver Blingui mais", NAMES)
    assert out == "Ça peut sauver lui, mais" and swaps == []


def test_names_that_sound_different_are_not_taken():
    out, swaps = take_names("il parle déjà", "Sous-titres par Séphyshana", NAMES)
    assert out == "il parle déjà" and swaps == []


def test_names_in_counts_multiword_names_and_ignores_case_and_accents():
    found = names_in("aube d'or et Skorn, puis SKORN et sephyshana", NAMES)
    assert found == {"Aube d'Or": 1, "Skorn": 2, "Séphyshana": 1}


def _base(i: int, text: str) -> dict:
    return {"id": f"l{i}", "text": text, "source": {"track_id": "t"}}


def test_strata_and_a_reproducible_sample():
    base = [
        _base(1, "Scorn est là"),
        _base(2, "sauver ce corne vite"),
        _base(3, "on y va"),
        _base(4, "rien à signaler"),
    ]
    a = {"l1": "Skorn est là", "l2": "sauver ce corne vite", "l3": "on y va", "l4": "rien"}
    b = {"l1": "Skorn est là", "l2": "sauver Skorn vite", "l3": "on y va", "l4": "rien"}
    all_cases = cases(base, {"A": a, "B": b}, NAMES)
    assert list(all_cases[0].texts) == methods(["A", "B"]) == ["O", "A", "B", "NA", "NB"]
    with_control = cases(base, {"A": a, "B": b, "P": a}, NAMES)
    assert list(with_control[0].texts) == ["O", "A", "B", "P", "NA", "NB"]  # nothing from P
    assert [c.stratum for c in all_cases] == ["other", "risky", "control", "control"]
    first, again = draw(all_cases, seed=5), draw(all_cases, seed=5)
    assert first == again
    assert first["population"] == {"other": 1, "risky": 1, "control": 2}
    assert sorted(first["line_ids"]) == ["l1", "l2", "l3", "l4"]


def test_scores_count_only_checked_lines_and_weight_by_stratum():
    def case(i: str, o: str, nb: str, stratum: str) -> LineCase:
        return LineCase(i, {"O": o, "A": o, "B": nb, "NA": o, "NB": nb}, stratum)

    all_cases = [
        case("r1", "ce corne", "Skorn", "risky"),
        case("r2", "lui", "Blingui", "risky"),
        case("c1", "on y va", "on y va", "control"),
        case("c2", "rien", "rien", "control"),
    ]
    design = {
        "population": {"risky": 10, "control": 100},
        "strata": {"risky": ["r1", "r2"], "control": ["c1", "c2"]},
    }
    gold = {
        "r1": Gold("Skorn", verified=True, cant_tell=False),
        "r2": Gold("lui", verified=True, cant_tell=False),
        "c1": Gold("on y va", verified=True, cant_tell=False),
        "c2": Gold("?", verified=False, cant_tell=True),  # can't tell: not scored
    }
    s = score(all_cases, design, gold, NAMES)
    assert s["checked"]["control"] == {"drawn": 2, "verified": 1, "cant_tell": 1}
    nb = s["methods"]["NB"]["strata"]["risky"]
    assert (nb["names_right"], nb["names_wrong"], nb["lines_with_wrong_name"]) == (1, 1, 1)
    assert s["methods"]["NB"]["session_estimate"] == {"names_right": 5, "names_wrong": 5}
    assert s["methods"]["O"]["strata"]["risky"]["names_right"] == 0
    assert s["methods"]["O"]["strata"]["control"]["wer"] == 0.0


def test_the_recorded_sample_is_read_only_for_its_own_review_base(tmp_path) -> None:
    import json

    from historia.core.clock import FakeClock
    from historia.review.base import corrections_dir
    from historia.review.session import ReviewSession
    from tests.support.review import FIXTURE_SCRIPT, scripted_session

    _, vault = scripted_session(tmp_path, FIXTURE_SCRIPT)
    with ReviewSession(vault, FakeClock()) as r:
        r.ensure_base("Ana")
        assert load_sample(r) is None
        path = corrections_dir(vault) / SAMPLE_FILE
        record = {"base_id": r.base.id, "line_ids": [r.lines()[0].id], "design": {}}
        path.write_text(json.dumps(record), encoding="utf-8")
        assert load_sample(r) == record
        path.write_text(json.dumps(record | {"base_id": "other"}), encoding="utf-8")
        assert load_sample(r) is None
