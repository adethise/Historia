"""Guards against: transcript text sent without its speaker's agreement."""

import json
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.review.glossary import Glossary
from historia.review.session import ReviewSession
from historia.skills import table, text_consent
from historia.skills.classify.prompt import render_system, render_window
from historia.skills.classify.source import glossary_terms, source_lines
from historia.skills.classify.windows import plan_windows
from historia.skills.table import Role
from historia.storage.lock import SessionLock
from tests.support.review import scripted_session

SCRIPT = [
    ("Alice", "la porte est verrouillée"),
    ("Bob", "je crochète la serrure"),
    ("Cat", "mon secret personnel"),
    ("Alice", "elle s'ouvre"),
]


@pytest.fixture
def world(tmp_path: Path):
    chronicle, vault = scripted_session(tmp_path, SCRIPT)
    people = {p["display_name"]: p for p in vault.read_manifest()["participants"]}
    return chronicle, vault, people


def test_nobody_has_agreed_by_default(world) -> None:
    _, vault, _ = world
    assert text_consent.agreed(vault, "anthropic") == set()
    with ReviewSession(vault, FakeClock(), write=False) as review:
        lines = source_lines(review, set())
    assert lines and all(x.withheld and x.text == "" for x in lines)
    assert plan_windows(lines) == []


def test_agreement_is_recorded_once_and_the_latest_answer_wins(world) -> None:
    _, vault, people = world
    alice = people["Alice"]["id"]
    clock = FakeClock()
    assert text_consent.record(vault, clock, "anthropic", {alice: True}, "Op") == 1
    assert text_consent.record(vault, clock, "anthropic", {alice: True}, "Op") == 0
    assert text_consent.agreed(vault, "anthropic") == {alice}
    assert text_consent.agreed(vault, "other-provider") == set()
    text_consent.record(vault, clock, "anthropic", {alice: False}, "Op")
    assert text_consent.agreed(vault, "anthropic") == set()
    events = [e for e in vault.read_audit().records if e["event"] == text_consent.EVENT]
    assert [e["agreed"] for e in events] == [True, False]
    assert all(e["recorded_by"] == "Op" and e["utc"] for e in events)


def test_agreement_is_refused_without_a_name_for_strangers_or_while_in_use(world) -> None:
    _, vault, people = world
    alice = people["Alice"]["id"]
    for answers, by in (({alice: True}, " "), ({"stranger": True}, "Op")):
        with pytest.raises(text_consent.TextConsentError):
            text_consent.record(vault, FakeClock(), "anthropic", answers, by)
    lock = SessionLock(vault.root)
    assert lock.try_acquire()
    try:
        with pytest.raises(text_consent.TextConsentError):
            text_consent.record(vault, FakeClock(), "anthropic", {alice: True}, "Op")
    finally:
        lock.release()
    assert text_consent.agreed(vault, "anthropic") == set()


def test_withheld_speech_and_identities_never_reach_a_prompt(world) -> None:
    chronicle, vault, people = world
    ok = {people["Alice"]["id"], people["Bob"]["id"]}
    roles = {
        people["Alice"]["discord_user_id"]: Role("gm"),
        people["Cat"]["discord_user_id"]: Role("player", ("Minou",)),
    }
    with ReviewSession(vault, FakeClock(), write=False) as review:
        lines = source_lines(review, ok)
        seats = table.seats(review.manifest, roles, ok)
    w = plan_windows(lines)[0]
    sent = render_system(seats, []) + render_window(w, seats)
    assert "verrouillée" in sent and "crochète" in sent
    assert "secret" not in sent and "Minou" not in sent
    assert sent.count("--- speech withheld ---") >= 2  # once in the prompt's explanation
    for p in people.values():
        for private in (p["id"], p["display_name"]):
            assert private not in sent
    assert vault.id not in sent and chronicle.name not in sent.split("# The table")[1]


def test_a_line_heard_on_someone_elses_microphone_needs_both_agreements(world) -> None:
    _, vault, people = world
    alice, bob = people["Alice"]["id"], people["Bob"]["id"]
    with ReviewSession(vault, FakeClock()) as review:
        line = next(x for x in review.lines() if x.participant_id == bob)
        review.set_speaker(line.id, alice, "Rev")
        only_alice = {x.id: x for x in source_lines(review, {alice})}
        both = {x.id: x for x in source_lines(review, {alice, bob})}
    assert only_alice[line.id].withheld and not both[line.id].withheld


def test_excluded_lines_are_not_sent(world) -> None:
    _, vault, people = world
    ids = {p["id"] for p in people.values()}
    with ReviewSession(vault, FakeClock()) as review:
        line = review.lines()[0]
        review.exclude(line.id, "noise", "Rev")
        assert line.id not in {x.id for x in source_lines(review, ids)}


def test_roles_are_snapshots_that_keep_absent_people(world) -> None:
    chronicle, _, _ = world
    clock = FakeClock()
    assert table.load_roles(chronicle) == {}
    assert table.save_roles(chronicle, clock, {"1": Role("gm")}, "Op")
    assert table.save_roles(chronicle, clock, {"2": Role("player", (" Seryn ", "", "Seryn"))}, "Op")
    assert not table.save_roles(chronicle, clock, {"1": Role("gm")}, "Op")
    assert table.load_roles(chronicle) == {"1": Role("gm"), "2": Role("player", ("Seryn",))}
    path = chronicle.root / table.TABLE_DIR / table.ROLES_FILE
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2
    with path.open("ab") as f:
        f.write(b'{"torn')
    assert table.load_roles(chronicle)["1"] == Role("gm")
    for bad, by in (({"1": Role("king")}, "Op"), ({"1": Role()}, "")):
        with pytest.raises(table.TableError):
            table.save_roles(chronicle, clock, bad, by)


def test_glossary_terms_leave_out_ambiguous_forms(world, tmp_path: Path) -> None:
    chronicle, _, _ = world
    g = Glossary(chronicle, FakeClock(), tmp_path / "mirror")
    g.add_entry("Seryn", "Rev")
    entry = g.find_canonical("Seryn")
    assert entry is not None
    g.add_variant(entry.id, "Sérine", "Rev", ambiguous=True)
    g.add_variant(entry.id, "Cérynne", "Rev")
    terms = glossary_terms(g)
    assert [(t.canonical, t.heard_as) for t in terms] == [("Seryn", ("Cérynne",))]
    assert glossary_terms(None) == []
    assert "entry" not in json.dumps([t.heard_as for t in terms])
