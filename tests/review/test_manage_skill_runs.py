"""Guards against: a deleted person's words surviving in prompts, raw model answers or
label events, and deleting a classification run taking a person's labels with it."""

import json
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.review import manage
from historia.review.manage import (
    ManageError,
    execute_delete,
    execute_delete_participant,
    plan_delete_participant,
    plan_delete_skill_run,
    plan_export,
    skill_runs,
)
from historia.review.session import ReviewSession
from historia.skills import text_consent
from historia.skills.classify.labels import LabelReview, export_labels
from historia.skills.classify.run import RunOptions, classify_session, list_runs, runs_dir
from historia.skills.classify.windows import WindowParams
from historia.storage.lock import SessionLock
from tests.support.fake_model import FakeModel
from tests.support.review import scripted_session

SCRIPT = [
    ("Alice", "la porte est verrouillée"),
    ("Bob", "motsecret de Bob"),
    ("Cat", "peut-être une blague"),
    ("Bob", "encore motsecret"),
    ("Alice", "motdeplacé sur mon micro"),
    ("Alice", "je frappe"),
]
ME = "Ana"


@pytest.fixture
def world(tmp_path: Path):
    chronicle, vault = scripted_session(tmp_path, SCRIPT)
    people = {p["display_name"]: p["id"] for p in vault.read_manifest()["participants"]}
    with ReviewSession(vault, FakeClock()) as r:
        moved = next(x for x in r.lines() if "motdeplacé" in x.text)
        r.set_speaker(moved.id, people["Bob"], ME)
    text_consent.record(vault, FakeClock(), "anthropic", dict.fromkeys(people.values(), True), ME)
    report = classify_session(
        chronicle,
        vault.id,
        FakeModel(),
        FakeClock(),
        RunOptions("fake-model", windows=WindowParams(3, 3, 1, 1)),
        author=ME,
    )
    with ReviewSession(vault, FakeClock()) as r:
        labels = LabelReview(r, FakeClock())
        labels.accept([x.id for x in labels.lines()], ME)
        labels.set_dimension([labels.lines()[-1].id], "fiction", "hypothetical", ME)
        export_labels(labels, FakeClock())
    return chronicle, vault, people, report.run_id


def everything(vault) -> str:
    return "\n".join(
        p.read_text("utf-8", errors="replace")
        for p in vault.root.rglob("*")
        if p.is_file() and p.suffix in (".json", ".jsonl", ".md", ".txt")
    )


def test_one_run_can_be_deleted_and_human_labels_stay(world) -> None:
    chronicle, vault, _, run_id = world
    assert skill_runs(vault) == [("classify-discourse", run_id)]
    plan = plan_delete_skill_run(vault, "classify-discourse", run_id)
    assert plan.items and all(run_id in i.path for i in plan.items)
    execute_delete(plan, chronicle, FakeClock(), ME)
    assert list_runs(vault) == []
    with ReviewSession(vault, FakeClock()) as r:
        labels = LabelReview(r, FakeClock())
        assert labels.run is None
        assert {x.origin for x in labels.labels().values()} == {"accepted", "corrected"}
    assert plan_delete_skill_run(vault, "classify-discourse", "nope").blocked
    assert plan_delete_skill_run(vault, "", "").blocked


def test_a_running_classification_blocks_deletion(world) -> None:
    chronicle, vault, _, run_id = world
    lock = SessionLock(vault.root)
    assert lock.try_acquire()
    try:
        with pytest.raises(ManageError, match="in use"):
            execute_delete(
                plan_delete_skill_run(vault, "classify-discourse", run_id),
                chronicle,
                FakeClock(),
                ME,
            )
    finally:
        lock.release()
    assert len(list_runs(vault)) == 1


def test_deleting_a_person_removes_their_words_from_every_run_and_label(world) -> None:
    chronicle, vault, people, run_id = world
    assert "motsecret" in everything(vault)
    with ReviewSession(vault, FakeClock(), write=False) as r:
        kept = [x.id for x in r.lines() if x.participant_id != people["Bob"]]
    plan = plan_delete_participant(vault, people["Bob"])
    listed = {i.path for i in plan.items}
    assert "corrections/labels.jsonl" in listed
    run_files = {
        p.relative_to(vault.root).as_posix() for p in runs_dir(vault).rglob("*") if p.is_file()
    }
    assert run_files <= listed  # every file was in the preview
    assert any("classification run" in n for n in plan.notes)
    counts = execute_delete_participant(plan, chronicle, FakeClock(), ME, confirm_title="Night")
    assert counts["derived_files"] == len(run_files) and counts["label_events"] == 3
    assert not (vault.root / "derived").exists()
    text = everything(vault)
    assert "motsecret" not in text and "ou bien une question" not in text  # the model's note
    with ReviewSession(vault, FakeClock()) as r:
        labels = LabelReview(r, FakeClock())
        assert labels.state.conflicts == []
        assert set(labels.state.human) == set(kept)
        assert labels.state.human[kept[-1]]["origin"] == "corrected"
        assert labels.run is None
        while labels.undo_last(ME):  # the history that stays is still consistent
            pass
        assert labels.state.human == {}


def test_a_crash_halfway_is_resumed_without_leaving_label_events(world, monkeypatch) -> None:
    chronicle, vault, people, _ = world
    plan = plan_delete_participant(vault, people["Bob"])

    real = manage._without_labels

    def crash(*a, **k):
        if manage.pending_participant_deletion(vault) is None:
            return real(*a, **k)  # still planning
        raise OSError("disk unplugged")  # the lines and corrections are already rewritten

    monkeypatch.setattr(manage, "_without_labels", crash)
    with pytest.raises(OSError):
        execute_delete_participant(plan, chronicle, FakeClock(), ME, confirm_title="Night")
    monkeypatch.undo()
    assert manage.pending_participant_deletion(vault) is not None
    execute_delete_participant(plan, chronicle, FakeClock(), ME, confirm_title="Night", resume=True)
    assert "motsecret" not in everything(vault)
    events = (vault.root / "corrections/labels.jsonl").read_text("utf-8").splitlines()
    assert len(events) == 4  # three accepted lines that stay, and one correction
    assert all('note":null' in e or '"note"' not in e for e in events)
    assert json.loads(events[0])["kind"] == "accept"


def test_export_can_include_the_classification(world) -> None:
    _, vault, _, run_id = world
    paths = {i.path for i in plan_export(vault, {"labels"}).items}
    assert "transcript/labels.jsonl" in paths
    assert f"derived/classify-discourse/{run_id}/run.json" in paths
    assert not any(p.startswith(("audio/", "stt/")) for p in paths)
    assert "corrections/labels.jsonl" in {i.path for i in plan_export(vault, {"review"}).items}
