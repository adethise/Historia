"""Deleting one participant's data from a session: the one sanctioned rewrite.

Guards: destroying another participant's evidence, leaving the deleted person's
speech in the transcript or the review, and a crash half-way leaving a silent
half-deletion.
"""

import hashlib
import json
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.review import manage
from historia.review.effective import export_effective
from historia.review.manage import (
    ManageError,
    execute_delete_participant,
    pending_participant_deletion,
    plan_delete_participant,
)
from historia.review.session import ReviewSession
from historia.storage.chronicle import Chronicle
from tests.support.review import FIXTURE_SCRIPT, scripted_session

ME = "Ana"


def _pid(vault, name: str) -> str:
    return next(p["id"] for p in vault.read_manifest()["participants"] if p["display_name"] == name)


def _others_fingerprint(vault, pid: str) -> dict[str, object]:
    """Everything that belongs to the other participants, byte for byte."""
    root = vault.root
    audio = {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.glob("audio/**/*")
        if p.is_file()
        and f"audio/{pid}/" not in p.relative_to(root).as_posix() + "/"
        and not p.relative_to(root).as_posix().startswith(f"audio/{pid}")
    }
    segments = {}
    raw = {}
    mine_tracks = {t["id"] for t in vault.read_manifest()["tracks"] if t["participant_id"] == pid}
    for run in (root / "stt").iterdir():
        lines = (run / "segments.jsonl").read_text("utf-8").splitlines()
        segments[run.name] = [x for x in lines if json.loads(x)["participant_id"] != pid]
        for f in (run / "raw").glob("*.json"):
            if f.name.split("-w")[0] not in mine_tracks:
                raw[f.relative_to(root).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
    return {"audio": audio, "segments": segments, "raw": raw}


@pytest.fixture
def world(tmp_path: Path):
    script = [*FIXTURE_SCRIPT[:6], ("Alice+Bob", "on lance les dés maintenant")]
    chronicle, vault = scripted_session(tmp_path, script)
    bob = _pid(vault, "Bob")
    with ReviewSession(vault, FakeClock()) as r:
        lines = r.lines()
        alice_line = next(x for x in lines if r.participant_name(x.participant_id) == "Alice")
        bob_line = next(x for x in lines if r.participant_name(x.participant_id) == "Bob")
        r.correct_text(alice_line.id, "Seryn ouvre la porte du vaisseau", ME)
        r.correct_text(bob_line.id, "on passe en hyperespace", ME)
        r.split(
            bob_line.id,
            (bob_line.start_offset_ns + bob_line.end_offset_ns) // 2,
            "on passe",
            "en hyperespace",
            ME,
        )
        # An Alice-track line attributed to Bob (his voice on her mic).
        other = next(
            x
            for x in r.lines()
            if r.participant_name(x.participant_id) == "Alice" and x.id != alice_line.id
        )
        r.set_speaker(other.id, bob, ME, reason="Bob's voice on Alice's mic")
        export_effective(r, FakeClock())
    return chronicle, vault, bob, alice_line.id, other.id


def test_preview_lists_every_affected_file(world) -> None:
    _, vault, bob, _, _ = world
    plan = plan_delete_participant(vault, bob)
    actions = {(i.path.split("/")[0], i.action) for i in plan.items}
    assert ("audio", "delete") in actions and ("stt", "rewrite") in actions
    assert ("corrections", "rewrite") in actions and ("transcript", "delete") in actions
    seg = next(i for i in plan.items if i.path.endswith("segments.jsonl"))
    assert seg.detail.startswith("removes ") and "of" in seg.detail
    assert all(
        i.path.startswith(f"audio/{bob}/") for i in plan.items if i.path.startswith("audio/")
    )


def test_only_that_person_is_removed(world) -> None:
    chronicle, vault, bob, alice_line, other = world
    before = _others_fingerprint(vault, bob)
    plan = plan_delete_participant(vault, bob)
    with pytest.raises(ManageError, match="title"):
        execute_delete_participant(plan, chronicle, FakeClock(), ME)
    counts = execute_delete_participant(plan, chronicle, FakeClock(), ME, confirm_title="Night")
    assert counts["segments"] > 0 and counts["audio_files"] > 0 and counts["lines_excluded"] == 1
    after = _others_fingerprint(vault, bob)
    assert after == before  # everyone else's evidence is byte-for-byte unchanged
    assert not (vault.root / "audio" / bob).exists()
    m = vault.read_manifest()
    assert all(t["participant_id"] != bob for t in m["tracks"])
    assert next(p for p in m["participants"] if p["id"] == bob)["data_deleted_utc"]
    for run in (vault.root / "stt").iterdir():
        meta = json.loads((run / "run.json").read_text("utf-8"))
        assert meta["redacted"] and all(i["participant_id"] != bob for i in meta["inputs"])
    with ReviewSession(vault, FakeClock()) as r:
        assert not r.conflicts
        assert r.line(alice_line).text == "Seryn ouvre la porte du vaisseau"  # kept
        assert r.line(other).excluded == "non_participant"
        assert all(x.participant_id != bob for x in r.lines(include_excluded=False))
    effective = (vault.root / "transcript" / "effective.md").read_text("utf-8")
    raw_md = (vault.root / "transcript" / "transcript.md").read_text("utf-8")
    assert "hyperespace" not in effective and "hyperespace" not in raw_md
    assert "Seryn ouvre" in effective
    log = manage.deletion_log(chronicle)[-1]
    assert log["target"] == {"kind": "participant", "participant_id": bob}
    assert "hyperespace" not in json.dumps(log)
    assert pending_participant_deletion(vault) is None


def test_crash_halfway_is_visible_and_resumable(world, monkeypatch) -> None:
    chronicle, vault, bob, _, _ = world
    before = _others_fingerprint(vault, bob)
    plan = plan_delete_participant(vault, bob)
    real_rmtree = manage.shutil.rmtree

    def crash(path, *a, **k):
        raise OSError("power cut")

    monkeypatch.setattr(manage.shutil, "rmtree", crash)
    with pytest.raises(OSError, match="power cut"):
        execute_delete_participant(plan, chronicle, FakeClock(), ME, confirm_title="Night")
    pending = pending_participant_deletion(vault)
    assert pending and pending["participant_id"] == bob  # visible, not silent
    assert (vault.root / "audio" / bob).exists()  # audio is removed last
    monkeypatch.setattr(manage.shutil, "rmtree", real_rmtree)
    chronicle = Chronicle.open(chronicle.root)
    execute_delete_participant(plan, chronicle, FakeClock(), ME, confirm_title="Night", resume=True)
    assert pending_participant_deletion(vault) is None
    assert not (vault.root / "audio" / bob).exists()
    assert _others_fingerprint(vault, bob) == before
    with ReviewSession(vault, FakeClock()) as r:
        assert not r.conflicts
