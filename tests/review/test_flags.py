"""Flags and the audit sample.

Guards: bleed (one voice heard on two microphones) staying attributed to the
wrong person unnoticed, uncertain words hidden, and an audit sample that changes
between restarts or covers only one speaker (a biased quality measure).
"""

from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.review.effective import effective_records
from historia.review.flags import audit_lines, create_audit_sample, flags, load_audit_sample
from historia.review.session import ReviewError, ReviewSession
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


def test_confident_or_not_words_raise_no_flag(tmp_path: Path) -> None:
    """User review (2026-11-22): low-confidence word flags read as random noise."""
    _, vault = scripted_session(tmp_path, [("Alice", "le ?vaisseau ?a décollé")])
    with ReviewSession(vault, FakeClock(), write=False) as r:
        assert flags(r) == {}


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


def test_verification_sample_is_written_once_and_checks_its_lines(tmp_path: Path) -> None:
    from historia.review.flags import load_verification_sample, write_verification_sample

    _, vault = scripted_session(tmp_path, FIXTURE_SCRIPT)
    with ReviewSession(vault, FakeClock()) as r:
        with pytest.raises(ReviewError, match="no review base"):
            write_verification_sample(r, [], ME, {})
        r.ensure_base(ME)
        ids = [x.id for x in r.lines()[:3]]
        with pytest.raises(ReviewError, match="not base lines"):
            write_verification_sample(r, [*ids, "nope"], ME, {})
        rec = write_verification_sample(r, ids, ME, {"seed": 3, "strata": {"a": 3}})
        assert rec["line_ids"] == ids and rec["design"]["seed"] == 3
        with pytest.raises(FileExistsError):
            write_verification_sample(r, ids, ME, {})
    with ReviewSession(vault, FakeClock(), write=False) as r:
        assert load_verification_sample(r)["line_ids"] == ids
        with pytest.raises(ReviewError, match="read-only"):
            write_verification_sample(r, ids, ME, {})
