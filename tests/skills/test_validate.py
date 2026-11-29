"""Guards against: a label attached to the wrong line, or a broken answer accepted."""

import json

import pytest

from historia.skills.classify import schema as S
from historia.skills.classify.attention import CONTRADICTION, DOUBT, RISKY, reasons
from historia.skills.classify.prompt import prompt_text
from historia.skills.classify.schema import LabelSet
from historia.skills.classify.validate import OutputInvalid, locate, validate
from historia.skills.classify.windows import plan_windows, text_hash
from tests.support.discourse import answer, answer_for, label, line, window_of


def test_a_valid_answer_maps_numbers_to_line_ids() -> None:
    w = window_of("je tue le baron", "quelle bonne idée")
    r = validate(answer(label(1, because=[2]), label(2)), w)
    assert [x.line_id for x in r.lines] == ["L0", "L1"]
    assert r.lines[0].sets[0].because == ("L1",)
    assert r.lines[0].text_sha256 == text_hash("je tue le baron")
    assert r.warnings == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{", "not JSON"),
        ("[]", "expected an object"),
        ('{"lines": [], "exchanges": {}}', "expected an object"),
        (answer(label(1)), "not labelled"),
        (answer(label(1), label(2), label(3)), "not in this window"),
        (answer(label(1), label(1), label(2)), "labelled twice"),
        (answer(label(1), label(2, mode="sung")), "unknown mode"),
        (answer(label(1), label(2, topic=["sport"])), "unknown topic"),
        (answer(label(1), label(2, garbled="no")), "garbled"),
        (answer(label(1), label("2")), "no line number"),
        (answer(label(1), label(True)), "no line number"),
        (
            answer(
                label(1),
                label(2),
                exchanges=[{"ex": 1, "what": "a", "outcome": "none", "doubt": None}] * 2,
            ),
            "described twice",
        ),
    ],
)
def test_hard_errors_refuse_the_whole_answer(text: str, message: str) -> None:
    with pytest.raises(OutputInvalid) as e:
        validate(text, window_of("un", "deux"))
    assert message in "; ".join(e.value.errors)


def test_soft_problems_are_dropped_and_reported() -> None:
    w = window_of("un", "deux")
    r = validate(answer(label(1, because=[99], ex=7), label(2, confidence="low", topic=[])), w)
    assert r.lines[0].sets[0].because == () and r.lines[0].exchange is None
    assert r.lines[1].sets[0].topic == ("unclear",)
    assert len(r.warnings) == 4


def test_enum_casing_is_ignored() -> None:
    r = validate(answer(label(1, mode="Narration", topic=["Fiction"])), window_of("un"))
    assert r.lines[0].sets[0].mode == "narration"


def test_two_parts_of_a_line_are_anchored_by_quotes() -> None:
    w = window_of("D’accord. Je lui demande, d’accord ?")
    r = validate(
        answer(
            label(1, act="declare_action", quote="Je lui demande"),
            label(1, act="agree", quote="d'accord."),  # other apostrophe and case
        ),
        w,
    )
    sets = r.lines[0].sets
    assert [s.act for s in sets] == ["agree", "declare_action"]  # text order
    assert sets[0].span == (0, 9) and sets[1].span == (10, 24)


def test_a_quote_that_is_not_in_the_line_keeps_its_labels_unanchored() -> None:
    w = window_of("je pars et je reviens")
    r = validate(answer(label(1, quote="je pars"), label(1, quote="il meurt")), w)
    anchored, loose = r.lines[0].sets
    assert anchored.span == (0, 7) and not anchored.unanchored
    assert loose.span is None and loose.unanchored and r.warnings


def test_repeated_words_get_distinct_spans() -> None:
    taken: list[tuple[int, int]] = []
    for expected in ((0, 3), (4, 7), None):
        span = locate("oui oui", "oui", taken)
        assert span == expected
        if span:
            taken.append(span)


def test_labels_for_context_lines_are_ignored() -> None:
    w = plan_windows([line(i) for i in range(130)])[0]
    last = max(w.numbered())
    data = json.loads(answer_for(w))
    data["lines"].append(label(last))
    r = validate(json.dumps(data), w)
    assert {x.line_id for x in r.lines} == w.target_ids
    assert r.warnings == [f"line {last} is context; its labels were ignored"]


def test_error_messages_never_contain_speech() -> None:
    w = window_of("un secret bien gardé", "deux")
    bad = answer(label(1, quote="un secret", mode="x"), label(1, quote="zzz privé"), label(2))
    with pytest.raises(OutputInvalid) as e:
        validate(bad, w)
    assert "secret" not in str(e.value) and "privé" not in str(e.value)


def test_schema_lists_every_value_and_requires_every_field() -> None:
    schema = S.output_schema()
    item = schema["properties"]["lines"]["items"]
    for name, values in S.DIMENSIONS.items():
        assert item["properties"][name]["enum"] == list(values)
    assert item["properties"]["topic"]["items"]["enum"] == list(S.TOPICS)
    for node in (schema, item, schema["properties"]["exchanges"]["items"]):
        assert node["required"] == list(node["properties"])
        assert node["additionalProperties"] is False
    assert list(schema["properties"]) == ["exchanges", "lines"]  # exchanges first


def test_a_window_schema_names_its_targets_and_their_count() -> None:
    """Guards against a local model labelling context lines or stopping early (real run,
    2026-11-29: 13 of 52 parts lost lines that way)."""
    base, window = S.output_schema(), S.output_schema([26, 27, 28])
    lines = window["properties"]["lines"]
    assert [x["properties"]["n"]["const"] for x in lines["prefixItems"]] == [26, 27, 28]
    assert lines["minItems"] == lines["maxItems"] == 3 and "items" not in lines
    rest = {k: v for k, v in lines["prefixItems"][0]["properties"].items() if k != "n"}
    assert rest == {k: v for k, v in base["properties"]["lines"]["items"]["properties"].items()
                    if k != "n"}
    assert "minItems" not in base["properties"]["lines"]


def test_every_value_is_explained_in_the_prompt() -> None:
    text = prompt_text()
    for values in (S.TOPICS, S.MODES, S.ACTS, S.SINCERITY, S.FICTION, S.OUTCOMES, S.CONFIDENCE):
        for v in values:
            assert f"`{v}`" in text, v


def _set(**kw) -> LabelSet:
    base = {"mode": "narration", "act": "describe", "sincerity": "sincere", "fiction": "narrated"}
    return LabelSet(topic=kw.pop("topic", ("fiction",)), **(base | kw))


def test_event_asserting_excludes_jokes_plans_and_claims() -> None:
    assert _set().asserts_event and _set(fiction="declared").asserts_event
    assert not _set(sincerity="joke").asserts_event
    for fiction in set(S.FICTION) - {"narrated", "declared"}:
        assert not _set(fiction=fiction).asserts_event


def test_attention_ranks_risky_events_before_contradictions_and_doubt() -> None:
    assert reasons([_set()], "gm") == []
    assert reasons([_set(garbled=True)], "gm")[0].rank == RISKY
    assert reasons([_set()], "player")[0].rank == CONTRADICTION
    assert reasons([_set(topic=("rules",))], "gm")[0].rank == CONTRADICTION
    assert reasons([_set(sincerity="joke")], "gm")[0].rank == CONTRADICTION
    assert reasons([_set(fiction="claimed", confidence="low")], "gm")[0].rank == DOUBT
    both = reasons([_set(confidence="low", topic=("rules",))], "gm")
    assert [r.rank for r in both] == [RISKY, CONTRADICTION]


def test_label_set_round_trip_and_value_check() -> None:
    s = _set(span=(0, 3), because=("L1",), note="ou bien une blague")
    assert LabelSet.from_dict(s.to_dict()) == s
    with pytest.raises(ValueError):
        LabelSet.from_dict(s.to_dict() | {"fiction": "true"})
