"""Guards against: a partial or failed run passing for a complete one, lost provenance,
evidence touched, and text sent that should not have been."""

import json
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.review.session import ReviewSession
from historia.skills import table, text_consent
from historia.skills.classify import run as R
from historia.skills.classify.run import (
    ClassifyError,
    RunOptions,
    classify_session,
    list_runs,
    load_results,
    runs_dir,
)
from historia.skills.classify.windows import WindowParams
from historia.skills.provider import ProviderError, Usage
from historia.skills.table import Role
from historia.storage.lock import SessionLock
from tests.support.fake_model import FAKE_PRICE, FakeModel, good_answer
from tests.support.review import assert_evidence_unchanged, evidence_hashes, scripted_session

SCRIPT = [
    ("Alice", "la porte est verrouillée"),
    ("Bob", "je frappe à la serrure"),
    ("Cat", "une blague sur le baron"),
    ("Alice", "peut-être demain"),
    ("Bob", "on continue"),
    ("Cat", "oui"),
]
PARAMS = WindowParams(min_lines=2, max_lines=2, context_lines=1, min_tail=1)  # 3 windows
OPTIONS = RunOptions("fake-model", windows=PARAMS, workers=2)


@pytest.fixture
def world(tmp_path: Path):
    chronicle, vault = scripted_session(tmp_path, SCRIPT)
    with ReviewSession(vault, FakeClock()) as review:
        review.ensure_base("Rev")
    everyone = {p["id"]: True for p in vault.read_manifest()["participants"]}
    text_consent.record(vault, FakeClock(), "anthropic", everyone, "Op")
    return chronicle, vault


def go(world, model=None, options=OPTIONS, **kw):
    chronicle, vault = world
    return classify_session(
        chronicle, vault.id, model or FakeModel(), FakeClock(), options, author="Op", **kw
    )


def test_a_complete_run_labels_every_line_and_records_its_provenance(world) -> None:
    chronicle, vault = world
    uid = vault.read_manifest()["participants"][0]["discord_user_id"]
    table.save_roles(chronicle, FakeClock(), {uid: Role("gm")}, "Op")
    before = evidence_hashes(vault)
    model, seen = FakeModel(), []
    report = go(world, model, progress=seen.append)
    assert (report.status, report.windows, report.done, report.lines) == ("completed", 3, 3, 6)
    assert report.usage == Usage(300, 150, 30, 15)
    assert report.cost_usd == pytest.approx(3 * FAKE_PRICE)
    assert seen[0].done == 0 and seen[-1].fraction == 1.0
    assert_evidence_unchanged(vault, before)

    (meta,) = list_runs(vault)
    given = meta["input"]
    with ReviewSession(vault, FakeClock(), write=False) as review:
        assert given["review_base_id"] == review.base.id
        assert given["transcript_revision"] == review.revision
        ids = [x.id for x in review.lines()]
    assert meta["skill"]["id"] == "classify-discourse"
    for key in ("prompt_sha256", "output_schema_sha256", "version"):
        assert meta["skill"][key]
    assert meta["model"] == "fake-model" and meta["provider"]["provider"] == "anthropic"
    assert meta["parameters"]["effort"] == "medium" and meta["started_by"] == "Op"
    assert given["seats"][0]["role"] == "gm"
    labelled = [x["line_id"] for _, r in load_results(vault, meta["id"]) for x in r["lines"]]
    assert labelled == ids

    root = runs_dir(vault) / meta["id"]
    assert (root / "system.txt").read_text(encoding="utf-8") == model.requests[0].system
    for d in sorted((root / "windows").iterdir()):
        sent = json.loads((d / "input.json").read_text(encoding="utf-8"))
        attempt = json.loads((d / "attempt-1.json").read_text(encoding="utf-8"))
        assert sent["prompt"] in [r.user for r in model.requests]
        assert attempt["response"]["raw"]["id"].startswith("msg_")
        assert attempt["response"]["request_id"] and attempt["response"]["usage"]
        assert json.loads((d / "attempt-1.check.json").read_text())["accepted"] is True


def test_the_raw_answer_is_saved_before_it_is_parsed(world, monkeypatch) -> None:
    def boom(text, window):
        raise RuntimeError("parser crashed")

    monkeypatch.setattr(R, "validate", boom)
    with pytest.raises(RuntimeError):
        go(world)
    _, vault = world
    (meta,) = list_runs(vault)
    assert list((runs_dir(vault) / meta["id"]).glob("windows/*/attempt-1.json"))
    assert load_results(vault, meta["id"]) == []


def test_an_invalid_answer_is_retried_once_and_both_are_kept(world) -> None:
    def reply(request, n):
        return "{}" if n == 1 else good_answer(request)

    report = go(world, FakeModel(reply))
    assert report.status == "completed"
    _, vault = world
    d = runs_dir(vault) / report.run_id / "windows" / "w001"
    assert json.loads((d / "attempt-1.check.json").read_text())["errors"]
    assert json.loads((d / "result.json").read_text())["attempt"] == 2


def test_a_provider_that_enforces_schemas_gets_each_window_s_targets(world) -> None:
    def reply(request, n):
        return "{}" if n == 1 else good_answer(request)

    model = FakeModel(reply)
    model.exact_schema = True
    assert go(world, model).status == "completed"
    assert sorted(r.attempt for r in model.requests)[-1] == 2  # a retry can be told apart
    for r in model.requests:
        lines = r.schema["properties"]["lines"]
        targets = [int(x.split("|")[0].strip("> ")) for x in r.user.splitlines() if x[:1] == ">"]
        assert lines["items"]["properties"]["n"]["enum"] == targets
        assert lines["minItems"] == len(targets)
    plain = FakeModel()  # does not say: the shared schema
    go(world, plain)
    assert "enum" not in plain.requests[0].schema["properties"]["lines"]["items"]["properties"]["n"]


def test_one_failed_window_makes_the_run_incomplete_and_resume_redoes_only_it(world) -> None:
    def second_window_fails(request, n):
        first_target = request.user[request.user.index("\n> ") :]
        return "{}" if "blague" in first_target.split("\n")[1] else good_answer(request)

    report = go(world, FakeModel(second_window_fails))
    assert report.status == "incomplete" and report.failed == ["w002"] and report.done == 2
    _, vault = world
    assert not (runs_dir(vault) / report.run_id / "windows/w002/result.json").exists()
    assert "blague" not in json.dumps(list_runs(vault))  # no speech in run.json

    again = FakeModel()
    resumed = go(world, again, resume=report.run_id)
    assert resumed.status == "completed" and resumed.run_id == report.run_id
    assert len(again.requests) == 1
    d = runs_dir(vault) / report.run_id / "windows" / "w002"
    assert sorted(p.name for p in d.glob("attempt-?.json")) == [
        "attempt-1.json",
        "attempt-2.json",
        "attempt-3.json",
    ]
    assert list_runs(vault)[0]["resumed"][0]["by"] == "Op"
    with pytest.raises(ClassifyError, match="nothing to retry"):
        go(world, resume=report.run_id)


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_refused_or_truncated_answers_are_never_accepted(world, stop) -> None:
    model = FakeModel()
    model.stop_reason = stop
    report = go(world, model)
    assert report.status == "failed" and report.done == 0
    per_window = 1 if stop == "refusal" else 2
    assert len(model.requests) == 3 * per_window
    if stop == "max_tokens":
        assert {r.max_output_tokens for r in model.requests} == {32_000, 64_000}


def test_an_answer_from_another_model_is_refused(world) -> None:
    model = FakeModel()
    model.answers_as = "other-model"
    assert go(world, model).status == "failed"
    model.answers_as = "fake-model-20260101"  # a dated snapshot of the requested model
    assert go(world, model).status == "completed"


def test_a_fatal_provider_error_stops_the_run_at_once(world) -> None:
    model = FakeModel(lambda request, n: ProviderError("auth", "the API key was not accepted"))
    report = go(world, model)
    assert report.status == "failed" and "key" in report.error
    assert len(model.requests) == 1


def test_a_network_failure_is_retried_then_resumable(world) -> None:
    def reply(request, n):
        return ProviderError("network", "down") if n > 1 else good_answer(request)

    report = go(world, FakeModel(reply))
    assert report.status == "incomplete" and report.done == 1
    assert go(world, resume=report.run_id).status == "completed"


def test_cost_limit_and_cancel_stop_before_the_next_window(world) -> None:
    capped = RunOptions("fake-model", windows=PARAMS, workers=1, max_cost_usd=FAKE_PRICE)
    report = go(world, options=capped)
    assert report.status == "incomplete" and report.done == 1 and "cost limit" in report.error
    model = FakeModel()
    report = go(world, model, cancelled=lambda: len(model.requests) >= 1)
    assert report.status == "cancelled" and report.done < 3
    unpriced = RunOptions("unpriced", windows=PARAMS, max_cost_usd=0.0)
    assert go(world, options=unpriced).status == "completed"  # unknown price, no limit


def test_a_killed_run_is_marked_abandoned_and_can_be_resumed(world, monkeypatch) -> None:
    _, vault = world
    report = go(world)
    root = runs_dir(vault) / report.run_id
    meta = json.loads((root / "run.json").read_text())
    meta["status"] = "running"  # as a killed process leaves it
    (root / "run.json").write_text(json.dumps(meta))
    (root / "windows/w003/result.json").unlink()
    (root / "windows/w003/attempt-1.check.json").unlink()  # killed between the two writes
    go(world)
    assert [m["status"] for m in list_runs(vault)] == ["abandoned", "completed"]
    assert go(world, resume=report.run_id).status == "completed"
    assert (root / "windows/w003/attempt-2.json").exists()


def test_resume_is_refused_when_text_or_agreement_changed(world) -> None:
    _, vault = world
    model = FakeModel(lambda r, n: ProviderError("network", "down") if n > 1 else good_answer(r))
    run_id = go(world, model).run_id
    bob = vault.read_manifest()["participants"][1]["id"]
    text_consent.record(vault, FakeClock(), "anthropic", {bob: False}, "Op")
    with pytest.raises(ClassifyError, match="changed"):
        go(world, resume=run_id)
    text_consent.record(vault, FakeClock(), "anthropic", {bob: True}, "Op")
    with ReviewSession(vault, FakeClock()) as review:
        review.correct_text(review.lines()[0].id, "autre chose", "Rev")
    with pytest.raises(ClassifyError, match="changed"):
        go(world, resume=run_id)


def test_withdrawn_text_is_not_sent_by_the_next_run(world) -> None:
    _, vault = world
    people = {p["display_name"]: p["id"] for p in vault.read_manifest()["participants"]}
    text_consent.record(vault, FakeClock(), "anthropic", {people["Cat"]: False}, "Op")
    model = FakeModel()
    report = go(world, model)
    assert report.status == "completed" and report.withheld == 2 and report.lines == 4
    assert all("blague" not in r.user + r.system for r in model.requests)
    assert len(list_runs(vault)[0]["input"]["withheld_line_ids"]) == 2


def test_a_pilot_classifies_only_its_windows(world) -> None:
    _, vault = world
    pilot = RunOptions("fake-model", windows=PARAMS, pilot=(2,))
    report = go(world, options=pilot)
    assert report.status == "completed" and report.windows == 1
    meta = list_runs(vault)[0]
    assert meta["purpose"] == "pilot"
    assert [w["status"] for w in meta["windows"]] == ["not_in_pilot", "done", "not_in_pilot"]
    with pytest.raises(ClassifyError, match="no window 9"):
        go(world, options=RunOptions("fake-model", windows=PARAMS, pilot=(9,)))


def test_refused_starts_send_and_write_nothing(world, tmp_path: Path) -> None:
    chronicle, vault = world
    model = FakeModel()
    with pytest.raises(ClassifyError):
        classify_session(chronicle, vault.id, model, FakeClock(), OPTIONS, author=" ")
    lock = SessionLock(vault.root)
    assert lock.try_acquire()
    try:
        with pytest.raises(ClassifyError, match="in use"):
            go(world, model, lock_timeout=0.0)
    finally:
        lock.release()
    nobody = {p["id"]: False for p in vault.read_manifest()["participants"]}
    text_consent.record(vault, FakeClock(), "anthropic", nobody, "Op")
    with pytest.raises(ClassifyError, match="agreed"):
        go(world, model)
    assert model.requests == [] and not runs_dir(vault).exists()


def test_a_session_without_a_review_base_gets_one_first(tmp_path: Path) -> None:
    chronicle, vault = scripted_session(tmp_path, SCRIPT[:2])
    everyone = {p["id"]: True for p in vault.read_manifest()["participants"]}
    text_consent.record(vault, FakeClock(), "anthropic", everyone, "Op")
    report = go((chronicle, vault))
    assert report.status == "completed"
    with ReviewSession(vault, FakeClock(), write=False) as review:
        assert review.base is not None and review.base.created_by == "Op"


def test_estimate_grows_with_the_text_and_costs_nothing(world) -> None:
    chronicle, vault = world
    prepared = R.prepare(chronicle, vault, FakeClock(), "anthropic", PARAMS)
    whole, one = R.estimate(prepared), R.estimate(prepared, [1])
    assert 0 < one.output_tokens < whole.output_tokens
    assert whole.cache_read_tokens == 2 * whole.cache_write_tokens
    assert not runs_dir(vault).exists()


def test_a_local_model_needs_no_agreement_and_withholds_nothing(tmp_path: Path) -> None:
    """Local processing is covered by the recording consent, as transcription is."""
    chronicle, vault = scripted_session(tmp_path, SCRIPT[:3])
    local = FakeModel()
    local.name, local.off_machine = "local", False
    report = classify_session(chronicle, vault.id, local, FakeClock(), OPTIONS, author="Op")
    assert report.status == "completed" and report.withheld == 0 and report.lines == 3
    assert list_runs(vault)[0]["input"]["text_left_the_computer"] is False
    assert any("blague" in r.user for r in local.requests)
    remote = FakeModel()
    with pytest.raises(ClassifyError, match="agreed"):
        classify_session(chronicle, vault.id, remote, FakeClock(), OPTIONS, author="Op")
    assert remote.requests == []
