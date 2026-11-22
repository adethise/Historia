"""Review base, correction journal, and fold (ADR 0009).

Guards: a correction rewriting raw output; a re-export or new STT run moving a
correction to the wrong line; two writers interleaving; an event whose recorded
previous value doesn't match being applied anyway; a speaker change detaching a
line from the audio it was heard on.
"""

import json
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.review.base import BaseError, corrections_dir, load_base
from historia.review.session import ReviewError, ReviewLocked, ReviewSession, open_review
from historia.transcription import export
from historia.transcription.export import export_transcript
from historia.transcription.run import transcribe_session
from tests.support.review import (
    ScriptedStt,
    assert_evidence_unchanged,
    evidence_hashes,
    reviewable_session,
)

ME = "Reviewer"


@pytest.fixture
def session(tmp_path: Path):
    chronicle, vault = reviewable_session(tmp_path)
    return chronicle, vault


def _first(review: ReviewSession, text_start: str):
    return next(x for x in review.lines() if x.text.startswith(text_start))


def test_viewing_creates_no_base_and_first_correction_freezes_it(session) -> None:
    _, vault = session
    before = evidence_hashes(vault)
    with ReviewSession(vault, FakeClock()) as r:
        assert r.base is None and r.revision == 0
        assert [x.text for x in r.lines()][0] == "Sérine ouvre la porte du vaisseau"
        assert load_base(vault) is None
        line = _first(r, "Sérine")
        ev = r.correct_text(line.id, "Seryn ouvre la porte du vaisseau", ME, reason="misheard name")
        assert ev["seq"] == 1 and ev["before"] == {"text": line.raw_text}
        assert r.base is not None and r.base.stt_run_id == r.stt_run_id
    assert_evidence_unchanged(vault, before)  # audio, runs, manifest, audit untouched
    base = load_base(vault)
    assert base is not None and len(base.lines) == 3


def test_corrections_survive_restart(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        line = _first(r, "Sérine")
        r.correct_text(line.id, "Seryn ouvre la porte du vaisseau", ME)
        r.mark_reviewed(line.id, True, ME)
    with ReviewSession(vault, FakeClock()) as r:
        again = r.line(line.id)
        assert again.text == "Seryn ouvre la porte du vaisseau" and again.reviewed
        assert again.raw_text == "Sérine ouvre la porte du vaisseau"
        assert [h.event["kind"] for h in r.history(line.id)] == ["text", "reviewed"]
        assert r.revision == 2 and not r.conflicts


def test_reexport_with_new_split_rule_and_new_run_cannot_move_corrections(
    session, monkeypatch
) -> None:
    chronicle, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        line = _first(r, "on passe")
        r.correct_text(line.id, "on passe en hyperespace avec Marata", ME)
        effective = [(x.id, x.text) for x in r.lines()]
    # The export rule changes (every word becomes its own line) and a new run is made.
    monkeypatch.setattr(export, "SPLIT_GAP_NS", 1)
    export_transcript(vault, FakeClock())
    transcribe_session(chronicle, vault.id, ScriptedStt(["autre chose"]), FakeClock())
    transcript_ids = [
        json.loads(x)["id"]
        for x in (vault.root / "transcript" / "segments.jsonl").read_text("utf-8").splitlines()
    ]
    assert line.id not in transcript_ids  # the projection did change...
    with ReviewSession(vault, FakeClock()) as r:  # ...the review did not
        assert [(x.id, x.text) for x in r.lines()] == effective
        assert not r.conflicts


def test_event_with_wrong_previous_value_is_reported_not_applied(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        line = _first(r, "demain")
        r.correct_text(line.id, "demain on court", ME)
        base_id = r.base.id
    forged = {
        "schema_version": 1,
        "id": "forged",
        "seq": 2,
        "utc": "x",
        "author": "x",
        "kind": "text",
        "target": {"base_id": base_id, "line_id": line.id},
        "before": {"text": "something else"},
        "after": {"text": "hijacked"},
        "origin": {"type": "manual"},
    }
    with (corrections_dir(vault) / "corrections.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(forged) + "\n")
    with ReviewSession(vault, FakeClock()) as r:
        assert r.line(line.id).text == "demain on court"
        assert [c.event_id for c in r.conflicts] == ["forged"]
        assert "expected 'something else'" in r.conflicts[0].reason
        r.mark_reviewed(line.id, True, ME)  # the next event still gets a fresh seq
        assert r.revision == 3


def test_every_revision_can_be_rebuilt(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        line = _first(r, "Sérine")
        r.correct_text(line.id, "Sérine ouvre la porte", ME)  # rev 1
        second = r.correct_text(line.id, "Seryn ouvre la porte", ME)  # rev 2
        assert second["supersedes"]
        r.revert(second["id"], ME, reason="was right before")  # rev 3
        texts = [r.at_revision(n).lines[line.id].text for n in range(4)]
    assert texts == [
        "Sérine ouvre la porte du vaisseau",
        "Sérine ouvre la porte",
        "Seryn ouvre la porte",
        "Sérine ouvre la porte",
    ]


def test_only_the_correction_in_effect_can_be_reverted(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        line = _first(r, "Sérine")
        first = r.correct_text(line.id, "A", ME)
        r.correct_text(line.id, "B", ME)
        with pytest.raises(ReviewError, match="later correction"):
            r.revert(first["id"], ME)
        assert r.line(line.id).text == "B"


def test_torn_last_line_is_ignored_and_next_append_is_clean(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        line = _first(r, "Sérine")
        r.correct_text(line.id, "Seryn ouvre la porte du vaisseau", ME)
    path = corrections_dir(vault) / "corrections.jsonl"
    with path.open("ab") as f:
        f.write(b'{"kind": "text", "half')
    with ReviewSession(vault, FakeClock()) as r:
        assert r.journal_report.torn_tail
        assert r.line(line.id).text.startswith("Seryn")
        r.mark_reviewed(line.id, True, ME)
    with ReviewSession(vault, FakeClock()) as r:
        assert r.line(line.id).reviewed and r.revision == 2
        assert r.journal_report.bad_lines == [2]  # the torn bytes stay, isolated


def test_second_writer_is_refused_and_falls_back_to_read_only(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as first:
        with pytest.raises(ReviewLocked):
            ReviewSession(vault, FakeClock())
        viewer = open_review(vault, FakeClock())
        assert viewer.read_only
        with pytest.raises(ReviewError, match="read-only"):
            viewer.correct_text(viewer.lines()[0].id, "x", ME)
        viewer.close()
        first.correct_text(first.lines()[0].id, "allowed", ME)


def test_speaker_change_keeps_source_track_and_only_recorded_participants(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        line = _first(r, "demain")
        names = {p["display_name"]: p["id"] for p in r.participants()}
        assert set(names) == {"Alice", "Bob", "Cat"}  # people with tracks, never characters
        track = line.track_id
        r.set_speaker(line.id, names["Alice"], ME, reason="bleed from Alice's mic")
        assert r.line(line.id).participant_id == names["Alice"]
        assert r.line(line.id).track_id == track  # audio is still where it was heard
        with pytest.raises(ReviewError, match="recorded participant"):
            r.set_speaker(line.id, "Seryn", ME)


def test_bounds_stay_within_the_recorded_track(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        line = _first(r, "Sérine")
        lo, hi = r.track_span_ns(line.track_id)
        with pytest.raises(ReviewError, match="recorded audio"):
            r.set_bounds(line.id, lo - 1, line.end_offset_ns, ME)
        with pytest.raises(ReviewError, match="before end"):
            r.set_bounds(line.id, line.end_offset_ns, line.start_offset_ns, ME)
        start = line.start_offset_ns
        r.set_bounds(line.id, start - 100_000_000, line.end_offset_ns, ME)
        assert r.line(line.id).start_offset_ns == start - 100_000_000


def test_batch_applies_and_reverts_as_a_unit(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        a, b = _first(r, "Sérine"), _first(r, "on passe")
        batch = r.correct_texts(
            {a.id: "Seryn ouvre la porte du vaisseau", b.id: "on passe en hyperespace avec Marata"},
            ME,
            reason="glossary",
        )
        assert batch and {r.line(a.id).text, r.line(b.id).text} == {
            "Seryn ouvre la porte du vaisseau",
            "on passe en hyperespace avec Marata",
        }
        assert r.revert_batch(batch, ME) == 2
        assert r.line(a.id).text == a.raw_text and r.line(b.id).text == b.raw_text


def test_refused_batch_writes_nothing(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        a = _first(r, "Sérine")
        with pytest.raises(ReviewError):
            r.correct_texts({a.id: "ok", "no-such-line": "x"}, ME)
        assert r.revision == 0 and r.base is None
    assert not (corrections_dir(vault) / "corrections.jsonl").exists()


def test_split_and_unsplit(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        line = _first(r, "on passe")
        mid = (line.start_offset_ns + line.end_offset_ns) // 2
        ev = r.split(line.id, mid, "on passe en hyperespace", "avec Maratha", ME)
        left, right = (r.line(c["id"]) for c in ev["after"]["children"])
        assert (left.start_offset_ns, left.end_offset_ns) == (line.start_offset_ns, mid)
        assert (right.start_offset_ns, right.end_offset_ns) == (mid, line.end_offset_ns)
        assert line.id not in {x.id for x in r.lines()}
        with pytest.raises(ReviewError, match="split"):
            r.correct_text(line.id, "x", ME)
        r.correct_text(right.id, "avec Marata", ME)
        assert {h.event["kind"] for h in r.history(right.id)} == {"split", "text"}
        with pytest.raises(ReviewError, match="corrected since"):
            r.revert(ev["id"], ME)
    with ReviewSession(vault, FakeClock()) as r:  # survives restart
        assert r.line(right.id).text == "avec Marata"


def test_tampered_base_opens_with_an_error(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        r.correct_text(r.lines()[0].id, "x y", ME)
        lines_file = corrections_dir(vault) / r.base.lines_file
    lines_file.write_bytes(lines_file.read_bytes().replace(b"vaisseau", b"vaisseaU"))
    with pytest.raises(BaseError, match="checksum"):
        ReviewSession(vault, FakeClock())


def test_exclusion_reason_and_unclear(session) -> None:
    _, vault = session
    with ReviewSession(vault, FakeClock()) as r:
        line = _first(r, "demain")
        with pytest.raises(ReviewError, match="exclusion reason"):
            r.exclude(line.id, "boring", ME)
        r.exclude(line.id, "bleed", ME)
        r.mark_unclear(line.id, "", ME)
        assert line.id not in {x.id for x in r.lines(include_excluded=False)}
        assert r.line(line.id).unclear == ""
        assert r.correct_text(line.id, line.text, ME) is None  # no-op writes nothing
