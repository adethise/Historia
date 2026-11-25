"""Export and deletion with a preview of every affected artifact.

Guards: deleting more than was previewed, deleting the run corrections depend
on, deleting evidence without a deliberate confirmation, an export overwriting
a file, and deletion logs that leak speech.
"""

import json
import zipfile
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.review.effective import export_effective
from historia.review.manage import (
    ManageError,
    deletion_log,
    execute_delete,
    execute_export,
    plan_delete_derived,
    plan_delete_run,
    plan_delete_session,
    plan_export,
)
from historia.review.session import ReviewSession
from historia.transcription.run import transcribe_session
from tests.support.review import FIXTURE_SCRIPT, ScriptedStt, scripted_session

ME = "Ana"


@pytest.fixture
def world(tmp_path: Path):
    chronicle, vault = scripted_session(tmp_path, FIXTURE_SCRIPT[:3])
    with ReviewSession(vault, FakeClock()) as r:
        r.correct_text(r.lines()[0].id, "Seryn ouvre la porte du vaisseau", ME)
        export_effective(r, FakeClock())
    return chronicle, vault


def test_export_lists_exactly_what_it_copies(world, tmp_path) -> None:
    _, vault = world
    plan = plan_export(vault, {"effective", "review"})
    paths = {i.path for i in plan.items}
    assert "transcript/effective.md" in paths and "corrections/base.json" in paths
    assert not any(p.startswith("audio/") for p in paths)
    assert all(i.action == "copy" for i in plan.items)
    dest = tmp_path / "out.zip"
    execute_export(plan, vault, dest)
    with zipfile.ZipFile(dest) as z:
        names = set(z.namelist())
    assert {f"{vault.id}/{p}" for p in paths} <= names
    with pytest.raises(FileExistsError):
        execute_export(plan, vault, dest)  # never overwrites
    audio = plan_export(vault, {"audio"})
    assert any("voices" in n for n in audio.notes)


def test_export_refuses_a_stale_preview(world, tmp_path) -> None:
    _, vault = world
    plan = plan_export(vault, {"effective"})
    (vault.root / "transcript" / "effective.md").write_text("changed", encoding="utf-8")
    with pytest.raises(ManageError, match="changed since the preview"):
        execute_export(plan, vault, tmp_path / "x.zip")


def test_derived_files_delete_without_title_and_are_logged_without_text(world) -> None:
    chronicle, vault = world
    plan = plan_delete_derived(vault)
    assert plan.items and {i.category for i in plan.items} == {"derived"}
    execute_delete(plan, chronicle, FakeClock(), ME, reason="tidy up")
    assert not (vault.root / "transcript").exists()
    assert (vault.root / "corrections" / "corrections.jsonl").exists()
    (entry,) = deletion_log(chronicle)
    assert entry["totals"]["derived"]["files"] == len(plan.items)
    assert "Seryn" not in json.dumps(entry) and "Sérine" not in json.dumps(entry)


def test_the_base_run_and_the_current_run_cannot_be_deleted(world) -> None:
    chronicle, vault = world
    current = vault.read_manifest()["current_stt_run"]
    assert "transcript run" in plan_delete_run(vault, current).blocked
    extra = transcribe_session(
        chronicle, vault.id, ScriptedStt(["x"]), FakeClock(), purpose="comparison"
    )
    plan = plan_delete_run(vault, extra.run_id)
    assert plan.blocked is None and all(
        i.path.startswith(f"stt/{extra.run_id}/") for i in plan.items
    )
    with pytest.raises(ManageError, match="type the session title"):
        execute_delete(plan, chronicle, FakeClock(), ME)
    execute_delete(plan, chronicle, FakeClock(), ME, confirm_title="Night")
    assert not (vault.root / "stt" / extra.run_id).exists()
    assert (vault.root / "stt" / current).exists()
    runs = {r["id"]: r for r in vault.read_manifest()["stt_runs"]}
    assert runs[extra.run_id]["status"] == "deleted"


def test_deleting_the_session_needs_the_title_and_a_fresh_preview(world) -> None:
    chronicle, vault = world
    plan = plan_delete_session(vault)
    assert {"evidence", "review", "derived"} <= {i.category for i in plan.items}
    (vault.root / "transcript" / "extra.txt").write_text("new", encoding="utf-8")
    with pytest.raises(ManageError, match="changed since the preview"):
        execute_delete(plan, chronicle, FakeClock(), ME, confirm_title="Night")
    assert vault.root.exists()
    plan = plan_delete_session(vault)
    execute_delete(plan, chronicle, FakeClock(), ME, confirm_title="Night", reason="asked")
    assert not vault.root.exists()
    assert deletion_log(chronicle)[-1]["operation"] == "delete the whole session"


def test_session_open_in_review_cannot_be_deleted(world) -> None:
    chronicle, vault = world
    with ReviewSession(vault, FakeClock()), pytest.raises(ManageError, match="Review tab"):
        execute_delete(
            plan_delete_session(vault), chronicle, FakeClock(), ME, confirm_title="Night"
        )
    assert vault.root.exists()
