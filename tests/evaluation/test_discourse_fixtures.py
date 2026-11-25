"""The fixtures, their scorer (fast), and the opt-in live gate (``-m llm``).

Guards against: a scorer that would not notice a joke turned into an event, and fixtures
that leak into the prompt they test.
"""

import json
from pathlib import Path

import pytest

from historia.evaluation.discourse import (
    CAST,
    GATED,
    Score,
    load_fixtures,
    run_fixtures,
    score_labels,
    source,
    summary_lines,
)
from historia.skills.classify.prompt import prompt_text
from historia.skills.classify.schema import LabelSet
from historia.skills.classify.windows import plan_windows
from historia.skills.provider import ModelResponse, Usage
from tests.support.discourse import answer, label
from tests.support.fake_model import FakeModel, targets

FOLDER = Path(__file__).resolve().parents[1] / "fixtures" / "discourse"


def gold(row) -> dict:
    """Labels that satisfy a fixture line's expectations."""
    kw = {name: accepted[0] for name, accepted in row.accepted.items()}
    if row.event is False and kw.get("fiction") in ("narrated", "declared"):
        kw["fiction"] = next(v for v in row.accepted["fiction"] if v not in ("narrated",))
    return kw


def perfect() -> FakeModel:
    by_text = {r.text: gold(r) for rows in load_fixtures(FOLDER) for r in rows}

    def reply(request, n):
        return answer(*(label(i, **by_text[text]) for i, _who, text in targets(request)))

    return FakeModel(reply)


def test_fixtures_are_well_formed_and_cover_the_agreed_cases() -> None:
    fixtures = load_fixtures(FOLDER)
    rows = [r for f in fixtures for r in f]
    assert len(fixtures) == 13 and 130 <= len(rows) <= 170
    assert len({r.id for r in rows}) == len(rows)
    names = {r.id.split(":")[0].split("-", 1)[1] for r in rows}
    assert {
        "sarcasm",
        "crosstalk",
        "joke-npc",
        "rules",
        "unaccepted",
        "buried-decision",
        "ic-lie",
        "garbled",
        "clarified-later",
    } <= names
    assert sum(1 for r in rows if r.event is False) >= 60
    assert sum(1 for r in rows if r.event is True) >= 30
    windows = plan_windows(source(fixtures))
    assert sorted(i for w in windows for i in w.target_ids) == sorted(r.id for r in rows)


def test_the_prompt_does_not_contain_the_fixtures() -> None:
    prompt = prompt_text().lower()
    for rows in load_fixtures(FOLDER):
        for r in rows:
            if len(r.text.split()) >= 4:
                assert r.text.lower() not in prompt, r.id
    for seat in CAST:
        assert not any(c.lower() in prompt for c in seat.characters)


def test_a_perfect_answer_passes_every_gate() -> None:
    score = run_fixtures(FOLDER, perfect(), "fake-model")
    assert score.passed, summary_lines(score)
    assert score.missed_events == [] and score.wrong == []
    assert all(score.rate(n) == 1.0 for n in GATED)
    assert json.dumps(score.to_dict()) and "PASSED" in summary_lines(score)[0]


def test_one_joke_turned_into_an_event_fails() -> None:
    model = perfect()
    good = model.reply

    def reply(request, n):
        data = json.loads(good(request, n))
        for i, _who, text in targets(request):
            if "brochette" in text:
                data["lines"] = [
                    x | {"sincerity": "sincere", "fiction": "declared"} if x["n"] == i else x
                    for x in data["lines"]
                ]
        return json.dumps(data)

    score = run_fixtures(FOLDER, FakeModel(reply), "fake-model")
    assert len(score.dangerous) == 1 and "03-joke-npc" in score.dangerous[0]
    assert not score.passed


def test_low_agreement_or_a_refused_window_fails() -> None:
    fixtures = load_fixtures(FOLDER)
    plain = LabelSet(("fiction",), "unclear", "other", "sincere", "unclear")
    labels = {r.id: (plain,) for rows in fixtures for r in rows}
    score = score_labels(fixtures, labels, Score("m"))
    assert score.dangerous == [] and not score.passed and score.missed_events
    refused = run_fixtures(FOLDER, FakeModel(lambda r, n: "{}"), "fake-model")
    assert refused.invalid_windows and not refused.passed

    class Cut(FakeModel):
        def complete(self, request):
            r = perfect().complete(request)
            return ModelResponse(r.text, "max_tokens", r.model, Usage())

    assert not run_fixtures(FOLDER, Cut(), "fake-model").passed


def test_a_second_label_set_cannot_hide_an_event() -> None:
    fixtures = load_fixtures(FOLDER)
    joke = next(r for rows in fixtures for r in rows if "brochette" in r.text)
    fine = LabelSet(("off_topic",), "out_of_character", "assert", "joke", "none")
    event = LabelSet(("fiction",), "narration", "describe", "sincere", "narrated")
    score = score_labels(fixtures, {joke.id: (fine, event)}, Score("m"))
    assert len(score.dangerous) == 1


@pytest.mark.parametrize(
    "bad", ["no bar", "P9 | x", "GM | ", "GM | x || fiction=true", "GM | x || topic=rules"]
)
def test_malformed_fixtures_are_refused(tmp_path: Path, bad: str) -> None:
    (tmp_path / "x.txt").write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError):
        load_fixtures(tmp_path)


@pytest.mark.llm
def test_live_gate_two_consecutive_passes(capsys) -> None:
    """Costs money. Run with: uv run pytest -m llm -s"""
    from historia.secrets_store import get_api_key
    from historia.skills.anthropic_provider import DEFAULT_MODEL, AnthropicProvider

    key = get_api_key()
    if not key:
        pytest.skip("no Anthropic API key")
    provider = AnthropicProvider(key)
    scores = [run_fixtures(FOLDER, provider, DEFAULT_MODEL) for _ in range(2)]
    with capsys.disabled():
        for s in scores:
            print("\n" + "\n".join(summary_lines(s)))
    assert all(s.passed for s in scores)
