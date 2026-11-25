"""Guards against: a person's label lost by a new run, a label shown for other text,
and labels that leak into the transcript's own history."""

import json
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.review.session import ReviewError, ReviewSession
from historia.skills import text_consent
from historia.skills.classify.labels import LABELS_FILE, LabelReview, export_labels, label_records
from historia.skills.classify.run import RunOptions, classify_session
from historia.skills.classify.schema import LabelSet
from historia.skills.classify.windows import WindowParams
from tests.support.fake_model import FakeModel, good_answer
from tests.support.review import assert_evidence_unchanged, evidence_hashes, scripted_session

SCRIPT = [
    ("Alice", "la porte est verrouillée"),
    ("Bob", "je frappe à la serrure"),
    ("Cat", "une blague sur le baron"),
    ("Alice", "peut-être demain"),
    ("Bob", "on continue"),
    ("Cat", "oui"),
]
OPTIONS = RunOptions(
    "fake-model", windows=WindowParams(2, 2, 1, 1), workers=1
)  # three windows of two lines


class World:
    def __init__(self, tmp_path: Path):
        self.chronicle, self.vault = scripted_session(tmp_path, SCRIPT)
        everyone = {p["id"]: True for p in self.vault.read_manifest()["participants"]}
        text_consent.record(self.vault, FakeClock(), "anthropic", everyone, "Op")
        self.review: ReviewSession | None = None

    def classify(self, model=None, **kw) -> str:
        self.close()
        options = kw.pop("options", OPTIONS)
        return classify_session(
            self.chronicle,
            self.vault.id,
            model or FakeModel(),
            FakeClock(),
            options,
            author="Op",
            **kw,
        ).run_id

    def open(self, write: bool = True) -> LabelReview:
        self.close()
        self.review = ReviewSession(self.vault, FakeClock(), write=write)
        return LabelReview(self.review, FakeClock())

    def close(self) -> None:
        if self.review is not None:
            self.review.close()
            self.review = None


@pytest.fixture
def world(tmp_path: Path):
    w = World(tmp_path)
    w.classify()
    yield w
    w.close()


def by_text(labels: LabelReview, fragment: str):
    return next(x for x in labels.lines() if fragment in x.text)


def test_model_labels_are_in_effect_without_any_review(world) -> None:
    labels = world.open()
    door = labels.label(by_text(labels, "porte"))
    assert door.status == "labelled" and door.origin == "model" and door.asserts_event
    joke = labels.label(by_text(labels, "blague"))
    assert joke.sets[0].sincerity == "joke" and not joke.asserts_event
    assert labels.label(by_text(labels, "peut-être")).rank is not None
    assert len(labels.exchanges()) == 3
    assert [i for e in labels.exchanges() for i in e.line_ids] == [x.id for x in labels.lines()]


def test_corrections_and_approvals_survive_a_new_run_and_a_restart(world) -> None:
    labels = world.open()
    door, strike = by_text(labels, "porte").id, by_text(labels, "frappe").id
    labels.set_dimension([strike], "fiction", "hypothetical", "Rev", reason="only proposed")
    labels.accept([door], "Rev")
    old_run = labels.run_id

    def everything_is_a_joke(request, n):
        data = json.loads(good_answer(request))
        for x in data["lines"]:
            x["sincerity"] = "joke"
        return json.dumps(data)

    new_run = world.classify(FakeModel(everything_is_a_joke))
    labels = world.open()
    assert labels.run_id == new_run != old_run
    corrected = labels.label(by_text(labels, "frappe"))
    assert corrected.origin == "corrected" and corrected.sets[0].fiction == "hypothetical"
    assert corrected.model.sets[0].sincerity == "joke"  # what the model now says
    accepted = labels.label(by_text(labels, "porte"))
    assert accepted.origin == "accepted" and accepted.sets[0].sincerity == "sincere"
    assert labels.label(by_text(labels, "continue")).sets[0].sincerity == "joke"
    event = labels.history(strike)[0]
    assert event["reason"] == "only proposed" and event["run_id"] == old_run
    assert event["model_sets"][0]["fiction"] == "declared" and event["author"] == "Rev"


def test_labels_never_touch_the_transcript_or_the_evidence(world) -> None:
    labels = world.open()
    before, revision = evidence_hashes(world.vault), labels.review.revision
    journal = world.vault.root / "corrections" / "corrections.jsonl"
    had = journal.read_bytes() if journal.exists() else None
    labels.accept([x.id for x in labels.lines()], "Rev")
    assert labels.review.revision == revision
    assert (journal.read_bytes() if journal.exists() else None) == had
    assert_evidence_unchanged(world.vault, before)


def test_a_text_correction_makes_the_label_stale_but_keeps_it(world) -> None:
    labels = world.open()
    line = by_text(labels, "frappe")
    labels.review.correct_text(line.id, "je frappe à la porte", "Rev")
    label = labels.label(line)
    assert label.stale and label.sets and "changed" in label.reasons[0].text
    labels.accept([line.id], "Rev")  # judged again for the new text
    assert not labels.label(line).stale
    labels.review.correct_text(line.id, "je frappe encore", "Rev")
    assert labels.label(line).stale and labels.label(line).origin == "accepted"


def test_the_parts_of_a_split_line_are_unlabelled(world) -> None:
    labels = world.open()
    line = by_text(labels, "frappe")
    mid = (line.start_offset_ns + line.end_offset_ns) // 2
    labels.review.split(line.id, mid, "je frappe", "à la serrure", "Rev")
    parts = [x for x in labels.lines() if x.parent_id == line.id]
    assert [labels.label(x).status for x in parts] == ["unlabelled", "unlabelled"]
    labels.set_dimension([parts[0].id], "fiction", "declared", "Rev")
    assert labels.label(parts[0]).sets[0].fiction == "declared"
    with pytest.raises(ReviewError):
        labels.accept([line.id], "Rev")


def test_undo_restores_exactly_what_was_there(world) -> None:
    labels = world.open()
    ids = [x.id for x in labels.lines()]
    before = labels.labels()
    labels.accept(ids, "Rev")
    labels.set_dimension(ids[:3], "mode", "in_character", "Rev")
    assert labels.undo_last("Rev") == ids[:3]
    assert all(labels.label(x).origin == "accepted" for x in labels.lines())
    assert labels.undo_last("Rev") == ids
    assert labels.labels() == before
    assert labels.undo_last("Rev") is None
    reopened = world.open()
    assert reopened.labels() == before and reopened.revision == labels.revision


def test_undo_of_one_line_skips_other_lines(world) -> None:
    labels = world.open()
    a, b = by_text(labels, "porte").id, by_text(labels, "frappe").id
    labels.set_dimension([a], "act", "question", "Rev")
    labels.set_dimension([b], "act", "question", "Rev")
    assert labels.undo_last("Rev", line_id=a) == [a]
    assert labels.label(by_text(labels, "frappe")).sets[0].act == "question"


def test_only_complete_runs_take_effect_unless_chosen(world) -> None:
    first = world.open().run_id

    def last_window_fails(request, n):
        return "{}" if "oui" in request.user.split("\n> ")[-1] else good_answer(request)

    partial = world.classify(FakeModel(last_window_fails))
    pilot = world.classify(
        options=RunOptions("fake-model", windows=WindowParams(2, 2, 1, 1), pilot=(1,))
    )
    labels = world.open()
    assert labels.run_id == first
    with pytest.raises(ReviewError):
        labels.use_run(pilot, "Rev")
    labels.use_run(partial, "Rev")
    assert labels.run_id == partial
    statuses = [labels.label(x).status for x in labels.lines()]
    assert statuses.count("labelled") == 4 and statuses.count("unlabelled") == 2
    assert world.open().run_id == partial  # the choice is kept
    labels = world.open()
    labels.undo_last("Rev")
    assert labels.run_id == first


def test_withheld_lines_say_so(world) -> None:
    people = {p["display_name"]: p["id"] for p in world.vault.read_manifest()["participants"]}
    text_consent.record(world.vault, FakeClock(), "anthropic", {people["Cat"]: False}, "Op")
    world.classify()
    labels = world.open()
    assert labels.label(by_text(labels, "blague")).status == "withheld"


def test_projection_has_every_line_and_filters_nothing(world) -> None:
    labels = world.open()
    joke = by_text(labels, "blague")
    labels.review.correct_text(joke.id, "une autre blague", "Rev")
    labels.accept([by_text(labels, "porte").id], "Rev")
    path = export_labels(labels, FakeClock())
    records = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    assert records == label_records(labels)
    assert [r["line_id"] for r in records] == [x.id for x in labels.lines()]
    by_id = {r["line_id"]: r for r in records}
    assert by_id[joke.id]["stale"] and by_id[joke.id]["labels"]
    assert by_id[by_text(labels, "porte").id]["origin"] == "accepted"
    assert all({"run_id", "exchange", "attention", "text_sha256"} <= r.keys() for r in records)
    assert "Ils parlent" not in path.read_text(encoding="utf-8")  # descriptions are display only
    summary = json.loads((path.parent / "labels.json").read_text(encoding="utf-8"))
    assert summary["line_count"] == 6 and summary["stale"] == 1


def test_refused_writes_leave_the_journal_alone(world) -> None:
    labels = world.open()
    line = by_text(labels, "porte")
    path = world.vault.root / "corrections" / LABELS_FILE
    for action in (
        lambda: labels.set_dimension([line.id], "fiction", "true", "Rev"),
        lambda: labels.set_dimension([line.id], "topic", [], "Rev"),
        lambda: labels.set_dimension(["nope"], "act", "agree", "Rev"),
        lambda: labels.accept([line.id], "  "),
        lambda: labels.use_run("nope", "Rev"),
    ):
        with pytest.raises(ReviewError):
            action()
    assert not path.exists()
    readonly = world.open(write=False)
    with pytest.raises(ReviewError):
        readonly.accept([line.id], "Rev")
    assert not path.exists()


def test_a_foreign_or_torn_event_is_reported_not_applied(world) -> None:
    labels = world.open()
    line = by_text(labels, "porte")
    labels.accept([line.id], "Rev")
    path = world.vault.root / "corrections" / LABELS_FILE
    foreign = labels.events[0] | {"seq": 99, "target": {"line_id": line.id, "base_id": "x"}}
    with path.open("ab") as f:
        f.write((json.dumps(foreign) + '\n{"torn').encode())
    labels = world.open()
    assert len(labels.state.conflicts) == 1 and labels.journal_report.torn_tail
    assert labels.label(by_text(labels, "porte")).origin == "accepted"
    assert labels.set_dimension([line.id], "act", "other", "Rev")
    assert world.open().label(line).sets[0].act == "other"


def test_set_labels_replaces_every_part_of_a_line(world) -> None:
    labels = world.open()
    line = by_text(labels, "frappe")
    two = [
        LabelSet(("fiction",), "narration", "declare_action", "sincere", "declared", span=(0, 9)),
        LabelSet(("table",), "out_of_character", "assert", "sincere", "none", span=(10, 22)),
    ]
    assert labels.set_labels(line.id, two, "Rev")
    assert labels.set_labels(line.id, two, "Rev") is None
    assert labels.label(line).sets == tuple(two)
    labels.set_dimension([line.id], "fiction", "abandoned", "Rev", part=0)
    assert [s.fiction for s in labels.label(line).sets] == ["abandoned", "none"]


def test_check_sample_is_stable_and_counts_dangerous_errors(world) -> None:
    labels = world.open()
    ids = labels.create_check_sample("Rev", seed=1)
    assert ids and labels.create_check_sample("Rev", seed=2) == ids
    assert world.open().check_sample() == ids
    labels = world.open()
    assert labels.check_result()["judged"] == 0
    strike = by_text(labels, "frappe").id
    labels.set_dimension([strike], "fiction", "hypothetical", "Rev")
    labels.accept([i for i in ids if i != strike], "Rev")
    result = labels.check_result()
    assert result["judged"] == len(ids) and result["dangerous"] == 1
    assert result["event"] == {"lines": 2, "judged": 2, "changed": 1, "dangerous": 1}


def test_no_classification_yet(tmp_path: Path) -> None:
    chronicle, vault = scripted_session(tmp_path, SCRIPT[:2])
    with ReviewSession(vault, FakeClock()) as review:
        labels = LabelReview(review, FakeClock())
        assert labels.run is None
        assert {x.status for x in labels.labels().values()} == {"unlabelled"}
        (only,) = labels.exchanges()
        assert only.what == "No classification yet" and len(only.line_ids) == 2
        with pytest.raises(ReviewError):
            labels.create_check_sample("Rev")
