"""Flags and the audit sample.

Guards: bleed (one voice heard on two microphones) staying attributed to the
wrong person unnoticed, uncertain words hidden, and an audit sample that changes
between restarts or covers only one speaker (a biased quality measure).
"""

from pathlib import Path

from historia.core.clock import FakeClock
from historia.review.effective import effective_records
from historia.review.flags import audit_lines, create_audit_sample, flags, load_audit_sample
from historia.review.session import ReviewSession
from tests.support.review import FIXTURE_SCRIPT, scripted_session

ME = "Ana"


def test_bleed_pair_is_flagged_and_marking_it_keeps_raw(tmp_path: Path) -> None:
    script = [
        ("Alice", "bonjour tout le monde"),
        ("Alice+Bob", "on lance les dés maintenant"),  # Bob's mic picked up Alice
        ("Bob", "très bien"),
    ]
    _, vault = scripted_session(tmp_path, script)
    with ReviewSession(vault, FakeClock()) as r:
        f = flags(r)
        bleed = {lid for lid, fl in f.items() if any(x.kind == "bleed" for x in fl)}
        assert len(bleed) == 2
        bob_copy = next(
            x for x in r.lines() if x.id in bleed and r.participant_name(x.participant_id) == "Bob"
        )
        assert "same words as Alice" in f[bob_copy.id][0].detail
        r.exclude(bob_copy.id, "bleed", ME)
        records, summary = effective_records(r)
        assert bob_copy.id not in {x["id"] for x in records}
        assert summary["excluded_lines"] == [{"id": bob_copy.id, "reason": "bleed"}]
        assert any(b["id"] == bob_copy.id for b in r.base.lines)  # raw line kept
        assert not any(x.kind == "bleed" for x in flags(r).get(bob_copy.id, []))


def test_low_confidence_content_words_are_flagged_until_reviewed(tmp_path: Path) -> None:
    _, vault = scripted_session(tmp_path, [("Alice", "le ?vaisseau ?a décollé")])
    with ReviewSession(vault, FakeClock()) as r:
        line = r.lines()[0]
        (flag,) = flags(r)[line.id]
        assert flag.kind == "low_confidence" and flag.detail == "uncertain words: vaisseau"
        r.mark_reviewed(line.id, True, ME)  # the reviewer listened: words were right
        assert line.id not in flags(r)


def test_audit_sample_is_stable_and_spread(tmp_path: Path) -> None:
    _, vault = scripted_session(tmp_path, FIXTURE_SCRIPT)
    with ReviewSession(vault, FakeClock()) as r:
        assert load_audit_sample(r) is None
        ids = create_audit_sample(r, ME, size=6, seed=7)
        assert len(ids) == 6 and r.base is not None
        speakers = {r.participant_name(r.line(i).participant_id) for i in ids}
        assert speakers == {"Alice", "Bob", "Cat"}
        assert create_audit_sample(r, ME, size=6) == ids  # created once
        r.split(
            ids[0],
            (r.line(ids[0]).start_offset_ns + r.line(ids[0]).end_offset_ns) // 2,
            "partie un",
            "partie deux",
            ME,
        )
    with ReviewSession(vault, FakeClock()) as r:
        assert load_audit_sample(r) == ids
        lines = audit_lines(r)
        assert len(lines) == 7  # the split line counts with both parts
