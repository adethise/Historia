"""Export and deletion with a preview of every affected artifact (roadmap Phase 2).

Every operation is two steps:

1. ``plan_*`` lists each file it would copy, delete, or rewrite, with its size and
   category (evidence, derived, review record), and a fingerprint of that listing.
2. ``execute_*`` recomputes the plan and refuses if anything changed since the
   preview, so it can never do more than the reviewer saw.

Deletions are logged in ``<Chronicle>/deletions.jsonl`` with counts and bytes,
never content. Raw evidence is removed only by an explicit deletion: the one
sanctioned exception to "raw output is never rewritten" (design study §9).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.review.base import corrections_dir, load_base
from historia.storage.chronicle import Chronicle
from historia.storage.journal import append_jsonl
from historia.storage.lock import SessionLock
from historia.storage.vault import SessionVault

DELETIONS_FILE = "deletions.jsonl"
EXPORT_PARTS = ("effective", "raw", "review", "labels", "audio", "stt")
#: Runs of skills that read the transcript (Phase 3): raw model output mixes speakers.
DERIVED_DIR = "derived"
LABELS_FILE = "labels.jsonl"  # in corrections/: label events (ADR 0015)


class ManageError(Exception):
    pass


@dataclass(frozen=True)
class Item:
    path: str  # relative to the session folder
    size: int
    category: str  # "evidence", "derived", "review", "glossary"
    action: str  # "copy", "delete", "rewrite"
    detail: str = ""  # e.g. "removes 812 of 2,977 segments"


@dataclass
class Plan:
    operation: str
    session_id: str
    target: dict[str, Any]
    items: list[Item]
    notes: list[str] = field(default_factory=list)
    blocked: str | None = None

    @property
    def fingerprint(self) -> str:
        h = hashlib.sha256()
        for item in sorted(self.items, key=lambda i: i.path):
            h.update(f"{item.path}\0{item.size}\0{item.action}\n".encode())
        return h.hexdigest()

    def totals(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for item in self.items:
            t = out.setdefault(item.category, {"files": 0, "bytes": 0})
            t["files"] += 1
            t["bytes"] += item.size
        return out

    def summary(self) -> str:
        parts = [
            f"{t['files']} {cat} file(s), {t['bytes'] / 1e6:.1f} MB"
            for cat, t in sorted(self.totals().items())
        ]
        return f"{self.operation}: " + ("; ".join(parts) if parts else "nothing")


def _category(rel: str) -> str:
    if rel.startswith(("audio/", "stt/")) or rel in ("manifest.json", "audit.jsonl"):
        return "evidence"
    if rel.startswith("corrections/"):
        return "review"
    return "derived"


def _files(root: Path, sub: str = "") -> list[Path]:
    base = root / sub if sub else root
    if base.is_file():
        return [base]
    if not base.exists():
        return []
    return sorted(p for p in base.rglob("*") if p.is_file())


def _items(vault: SessionVault, paths: list[Path], action: str) -> list[Item]:
    return [
        Item(
            p.relative_to(vault.root).as_posix(),
            p.stat().st_size,
            _category(p.relative_to(vault.root).as_posix()),
            action,
        )
        for p in paths
        if p.name != ".lock"
    ]


# -- export -------------------------------------------------------------------------------


def plan_export(vault: SessionVault, parts: set[str]) -> Plan:
    unknown = parts - set(EXPORT_PARTS)
    if unknown:
        raise ManageError(f"unknown export part(s): {', '.join(sorted(unknown))}")
    paths: list[Path] = [vault.root / "manifest.json"]
    t = vault.root / "transcript"
    if "effective" in parts:
        paths += [t / n for n in ("effective.md", "effective.jsonl", "effective.json")]
    if "raw" in parts:
        paths += [t / n for n in ("transcript.md", "segments.jsonl", "export.json")]
    if "review" in parts:
        paths += _files(vault.root, "corrections")
    if "labels" in parts:
        paths += [t / n for n in ("labels.jsonl", "labels.json")]
        paths += _files(vault.root, DERIVED_DIR)
    if "audio" in parts:
        paths += _files(vault.root, "audio")
    if "stt" in parts:
        paths += _files(vault.root, "stt")
    paths = [p for p in dict.fromkeys(paths) if p.is_file()]
    plan = Plan("export", vault.id, {"parts": sorted(parts)}, _items(vault, paths, "copy"))
    if "effective" in parts and not (t / "effective.jsonl").is_file():
        plan.notes.append("No corrected transcript exported yet: export it from the Review tab.")
    if "audio" in parts:
        plan.notes.append(
            "The archive will contain participants' voices. Share it only as the group agreed."
        )
    return plan


def execute_export(
    plan: Plan, vault: SessionVault, dest: Path, glossary_file: Path | None = None
) -> Path:
    """Write the planned files to a new zip at ``dest`` (never overwrites)."""
    fresh = plan_export(vault, set(plan.target["parts"]))
    if fresh.fingerprint != plan.fingerprint:
        raise ManageError("the session's files changed since the preview; preview again")
    with zipfile.ZipFile(dest, "x", compression=zipfile.ZIP_DEFLATED) as z:
        for item in plan.items:
            z.write(vault.root / item.path, f"{vault.id}/{item.path}")
        if glossary_file is not None and glossary_file.is_file():
            z.write(glossary_file, "glossary/glossary.jsonl")
        z.writestr(
            f"{vault.id}/EXPORT.json",
            json.dumps(
                {
                    "session_id": vault.id,
                    "parts": plan.target["parts"],
                    "files": len(plan.items),
                    "fingerprint": plan.fingerprint,
                },
                indent=2,
            ),
        )
    return dest


# -- deletion -----------------------------------------------------------------------------


def plan_delete_derived(vault: SessionVault) -> Plan:
    """Rebuildable exports only (transcript/). Nothing is lost."""
    items = _items(vault, _files(vault.root, "transcript"), "delete")
    plan = Plan("delete derived files", vault.id, {"kind": "derived"}, items)
    plan.notes.append("These files are rebuilt by 'Export' / 'historia export'.")
    return plan


def plan_delete_run(vault: SessionVault, run_id: str) -> Plan:
    manifest = vault.read_manifest()
    runs = {r["id"]: r for r in manifest.get("stt_runs", [])}
    items = _items(vault, _files(vault.root, f"stt/{run_id}"), "delete")
    plan = Plan("delete an STT run", vault.id, {"kind": "run", "run_id": run_id}, items)
    if run_id not in runs and not items:
        plan.blocked = "no such run"
    elif run_id == manifest.get("current_stt_run"):
        plan.blocked = "this is the session's transcript run; it cannot be deleted on its own"
    else:
        base = load_base(vault)
        if base is not None and base.stt_run_id == run_id:
            plan.blocked = "corrections are attached to this run (the review base)"
    return plan


def plan_delete_skill_run(vault: SessionVault, skill: str, run_id: str) -> Plan:
    """One classification run: its prompts, raw answers and labels. Labels a person set
    or accepted stay (they are review records)."""
    items = _items(vault, _files(vault.root, f"{DERIVED_DIR}/{skill}/{run_id}"), "delete")
    plan = Plan(
        "delete a classification run",
        vault.id,
        {"kind": "skill_run", "skill": skill, "run_id": run_id},
        items,
    )
    if not skill or not run_id or not items:
        plan.blocked = "no such run"
    plan.notes.append(
        "This cannot be rebuilt without calling the model again. Labels that a person "
        "corrected or accepted are kept."
    )
    return plan


def skill_runs(vault: SessionVault) -> list[tuple[str, str]]:
    """``(skill, run id)`` of every run folder under ``derived/``."""
    root = vault.root / DERIVED_DIR
    return [
        (s.name, r.name)
        for s in (sorted(root.iterdir()) if root.exists() else [])
        if s.is_dir()
        for r in sorted(s.iterdir())
        if r.is_dir()
    ]


def plan_delete_session(vault: SessionVault) -> Plan:
    items = _items(vault, _files(vault.root), "delete")
    plan = Plan("delete the whole session", vault.id, {"kind": "session"}, items)
    plan.notes.append(
        "The campaign glossary keeps names learned from this session (spellings only, "
        "no speech). Remove them in the Glossary window if needed."
    )
    return plan


def _same(plan: Plan, fresh: Plan) -> None:
    if fresh.fingerprint != plan.fingerprint:
        raise ManageError("files changed since the preview; nothing was deleted. Preview again.")
    if fresh.blocked:
        raise ManageError(f"not allowed: {fresh.blocked}")


def _log(chronicle: Chronicle, clock: Clock, plan: Plan, author: str, reason: str) -> None:
    append_jsonl(
        chronicle.root / DELETIONS_FILE,
        {
            "utc": iso_utc(clock.utc_now()),
            "by": author,
            "reason": reason,
            "operation": plan.operation,
            "session_id": plan.session_id,
            "target": plan.target,
            "totals": plan.totals(),
            "fingerprint": plan.fingerprint,
        },
    )


def _remove(vault: SessionVault, items: list[Item]) -> None:
    for item in items:
        (vault.root / item.path).unlink(missing_ok=True)
    dirs = sorted({(vault.root / i.path).parent for i in items}, key=lambda p: -len(p.parts))
    for d in dirs:
        while d != vault.root and d.exists() and not any(d.iterdir()):
            d.rmdir()
            d = d.parent


def execute_delete(
    plan: Plan,
    chronicle: Chronicle,
    clock: Clock,
    author: str,
    *,
    reason: str = "",
    confirm_title: str | None = None,
) -> None:
    """Delete exactly what ``plan`` listed. Evidence needs the session title typed."""
    if plan.blocked:
        raise ManageError(f"not allowed: {plan.blocked}")
    if not author.strip():
        raise ManageError("deletions need a name")
    vault = chronicle.open_session_vault(plan.session_id)
    manifest = vault.read_manifest()
    has_evidence = any(i.category in ("evidence", "review") for i in plan.items)
    title = manifest.get("title") or vault.id
    if has_evidence and (confirm_title or "").strip() != title:
        raise ManageError(f"type the session title ({title}) to confirm deleting evidence")
    kind = plan.target["kind"]
    session_lock = SessionLock(vault.root)
    if not session_lock.try_acquire(timeout=1.0):
        raise ManageError("the session is in use (recording, recovery, or transcription)")
    review_lock = SessionLock(corrections_dir(vault)) if corrections_dir(vault).exists() else None
    try:
        if review_lock is not None and not review_lock.try_acquire(timeout=0.5):
            raise ManageError("the session is open in the Review tab; close it first")
        fresh = {
            "derived": lambda: plan_delete_derived(vault),
            "run": lambda: plan_delete_run(vault, plan.target["run_id"]),
            "skill_run": lambda: plan_delete_skill_run(
                vault, plan.target["skill"], plan.target["run_id"]
            ),
            "session": lambda: plan_delete_session(vault),
        }[kind]()
        _same(plan, fresh)
        if kind == "run":
            _remove(vault, plan.items)
            for r in manifest.get("stt_runs", []):
                if r["id"] == plan.target["run_id"]:
                    r["status"] = "deleted"
            vault.write_manifest(manifest)
            vault.audit(
                {
                    "event": "stt_run_deleted",
                    "utc": iso_utc(clock.utc_now()),
                    "offset_ns": None,
                    "session_id": vault.id,
                    "by": author,
                    "run_id": plan.target["run_id"],
                    "files": len(plan.items),
                }
            )
        elif kind in ("derived", "skill_run"):
            _remove(vault, plan.items)
        else:
            if review_lock is not None:
                review_lock.release()
                review_lock = None
            session_lock.release()
            shutil.rmtree(vault.root)
        _log(chronicle, clock, plan, author, reason)
    finally:
        if review_lock is not None:
            review_lock.release()
        session_lock.release()


# -- deleting one participant's data from a session ----------------------------------------

MARKER = ".deleting-participant.json"


def _jsonl(path: Path) -> list[str]:
    return (
        [x for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        if path.exists()
        else []
    )


def _descendants(events: list[dict[str, Any]], roots: set[str]) -> set[str]:
    out = set(roots)
    changed = True
    while changed:
        changed = False
        for e in events:
            if e.get("kind") == "split" and (e.get("target") or {}).get("line_id") in out:
                for c in (e.get("after") or {}).get("children", []):
                    if c["id"] not in out:
                        out.add(c["id"])
                        changed = True
    return out


def _participant_scope(vault: SessionVault, pid: str) -> dict[str, Any]:
    """Everything that holds this participant's speech in the session."""
    manifest = vault.read_manifest()
    tracks = {t["id"] for t in manifest.get("tracks", []) if t["participant_id"] == pid}
    runs = (
        sorted(p.name for p in (vault.root / "stt").iterdir())
        if (vault.root / "stt").exists()
        else []
    )
    seg_counts = {}
    for run in runs:
        lines = _jsonl(vault.root / "stt" / run / "segments.jsonl")
        mine = sum(1 for x in lines if json.loads(x).get("participant_id") == pid)
        if mine:
            seg_counts[run] = (mine, len(lines))
    raw = [
        f
        for run in runs
        for t in tracks
        for f in sorted((vault.root / "stt" / run / "raw").glob(f"{t}-w*.json"))
    ]
    base = load_base(vault)
    base_ids = {b["id"] for b in base.lines if b["source"]["track_id"] in tracks} if base else set()
    events = _jsonl(corrections_dir(vault) / "corrections.jsonl")
    parsed = [json.loads(x) for x in events]
    gone = _descendants(parsed, base_ids)
    dropped = [e for e in parsed if (e.get("target") or {}).get("line_id") in gone]
    return {
        "manifest": manifest,
        "tracks": tracks,
        "runs": runs,
        "segments": seg_counts,
        "raw": raw,
        "base": base,
        "base_ids": base_ids,
        "events": parsed,
        "dropped_events": dropped,
        "gone_lines": gone | _attributed_lines(base, parsed, pid),
    }


def _attributed_lines(base: Any, events: list[dict[str, Any]], pid: str) -> set[str]:
    """Lines on other people's tracks that were ever attributed to this person."""
    if base is None:
        return set()
    return {
        e["target"]["line_id"]
        for e in events
        if e.get("kind") == "speaker"
        and pid
        in (
            (e.get("after") or {}).get("participant_id"),
            (e.get("before") or {}).get("participant_id"),
        )
    }


def _without_labels(vault: SessionVault, gone: set[str]) -> tuple[list[str], int]:
    """Label events without those lines, and how many there were.

    A model's notes may paraphrase anyone, so they are cleared from the events that stay
    (everywhere at once, so each event still matches the one before it)."""
    from historia.storage.journal import dumps

    def clear(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: None if k == "note" else clear(v) for k, v in value.items()}
        if isinstance(value, list):
            return [clear(v) for v in value]
        return value

    kept, total = [], 0
    for raw in _jsonl(corrections_dir(vault) / LABELS_FILE):
        try:
            e = json.loads(raw)
        except ValueError:
            total += 1  # a torn line may hold anything: drop it
            continue
        total += 1
        if (e.get("target") or {}).get("line_id") not in gone:
            kept.append(dumps(clear(e)))
    return kept, total


def plan_delete_participant(vault: SessionVault, participant_id: str) -> Plan:
    scope = _participant_scope(vault, participant_id)
    m = scope["manifest"]
    person = next((p for p in m.get("participants", []) if p["id"] == participant_id), None)
    name = (person or {}).get("display_name") or participant_id
    items: list[Item] = []
    items += _items(vault, _files(vault.root, f"audio/{participant_id}"), "delete")
    items += _items(vault, scope["raw"], "delete")
    for run, (mine, total) in scope["segments"].items():
        p = vault.root / "stt" / run / "segments.jsonl"
        items.append(
            Item(
                p.relative_to(vault.root).as_posix(),
                p.stat().st_size,
                "evidence",
                "rewrite",
                f"removes {mine} of {total} segments",
            )
        )
    for run in scope["runs"]:
        p = vault.root / "stt" / run / "run.json"
        if p.exists():
            items.append(
                Item(
                    f"stt/{run}/run.json",
                    p.stat().st_size,
                    "evidence",
                    "rewrite",
                    "drops this person's inputs; marked redacted",
                )
            )
    items.append(
        Item(
            "manifest.json",
            (vault.root / "manifest.json").stat().st_size,
            "evidence",
            "rewrite",
            "drops this person's tracks",
        )
    )
    base = scope["base"]
    if base is not None and scope["base_ids"]:
        lp = corrections_dir(vault) / base.lines_file
        items.append(
            Item(
                f"corrections/{base.lines_file}",
                lp.stat().st_size,
                "review",
                "rewrite",
                f"removes {len(scope['base_ids'])} of {len(base.lines)} lines",
            )
        )
        items.append(
            Item(
                "corrections/base.json",
                (corrections_dir(vault) / "base.json").stat().st_size,
                "review",
                "rewrite",
                "new line count and checksum",
            )
        )
    if scope["dropped_events"]:
        cp = corrections_dir(vault) / "corrections.jsonl"
        items.append(
            Item(
                "corrections/corrections.jsonl",
                cp.stat().st_size,
                "review",
                "rewrite",
                f"removes {len(scope['dropped_events'])} correction(s) of those lines",
            )
        )
    labels_path = corrections_dir(vault) / LABELS_FILE
    if labels_path.exists():
        kept, total = _without_labels(vault, scope["gone_lines"])
        items.append(
            Item(
                f"corrections/{LABELS_FILE}",
                labels_path.stat().st_size,
                "review",
                "rewrite",
                f"removes {total - len(kept)} of {total} label event(s); clears the model's notes",
            )
        )
    items += _items(vault, _files(vault.root, DERIVED_DIR), "delete")
    items += _items(vault, _files(vault.root, "transcript"), "delete")
    plan = Plan(
        f"delete {name}'s data from this session",
        vault.id,
        {"kind": "participant", "participant_id": participant_id},
        items,
    )
    if person is None:
        plan.blocked = "no such participant"
    elif not scope["tracks"]:
        plan.blocked = f"{name} has no recorded audio in this session"
    plan.notes += [
        "Everyone else's audio, transcript segments and corrections stay byte-for-byte.",
        "The transcript is rebuilt without this person afterwards.",
        "Every classification run of this session is deleted, because a model's answers mix "
        "speakers. Labels set or accepted by a person for the others are kept; the "
        "session can be classified again.",
        "Lines on other people's tracks that were attributed to this person are excluded "
        "from the corrected transcript; that audio stays on those tracks.",
        "The consent history (audit log) keeps who consented, without any speech.",
    ]
    return plan


def pending_participant_deletion(vault: SessionVault) -> dict[str, Any] | None:
    path = vault.root / MARKER
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _participant_steps(
    vault: SessionVault, pid: str, clock: Clock, author: str, reason: str
) -> dict[str, int]:
    """Idempotent: running it again after a crash finishes the job."""
    from historia.storage.atomic import replace_file
    from historia.storage.journal import dumps

    counts = Counter()
    manifest = vault.read_manifest()
    tracks = {t["id"] for t in manifest.get("tracks", []) if t["participant_id"] == pid}
    tracks |= set(json.loads((vault.root / MARKER).read_text(encoding="utf-8")).get("tracks", []))
    stt = vault.root / "stt"
    for run_dir in sorted(stt.iterdir()) if stt.exists() else []:
        seg = run_dir / "segments.jsonl"
        lines = _jsonl(seg)
        keep = [x for x in lines if json.loads(x).get("participant_id") != pid]
        if len(keep) != len(lines):
            replace_file(seg, "".join(x + "\n" for x in keep).encode("utf-8"))
            counts["segments"] += len(lines) - len(keep)
        for f in run_dir.glob("raw/*-w*.json"):
            if f.name.split("-w")[0] in tracks:
                f.unlink()
                counts["raw_windows"] += 1
        run_json = run_dir / "run.json"
        if run_json.exists():
            meta = json.loads(run_json.read_text(encoding="utf-8"))
            inputs = [i for i in meta.get("inputs", []) if i.get("track_id") not in tracks]
            if inputs != meta.get("inputs", []) or not meta.get("redacted"):
                meta["inputs"] = inputs
                meta.setdefault("redactions", [])
                if pid not in [r["participant_id"] for r in meta["redactions"]]:
                    meta["redactions"].append(
                        {"participant_id": pid, "utc": iso_utc(clock.utc_now())}
                    )
                meta["redacted"] = True
                replace_file(run_json, (dumps(meta) + "\n").encode("utf-8"))
    # Review records.
    base = load_base_unchecked(vault)
    if base is not None:
        meta, lines_path, lines = base
        gone_base = {b["id"] for b in lines if b["source"]["track_id"] in tracks}
        jpath = corrections_dir(vault) / "corrections.jsonl"
        raw_events = _jsonl(jpath)
        parsed = [json.loads(x) for x in raw_events]
        gone = _descendants(parsed, gone_base)
        if gone_base:
            keep_lines = [b for b in lines if b["id"] not in gone_base]
            data = "".join(dumps(b) + "\n" for b in keep_lines).encode("utf-8")
            replace_file(lines_path, data)
            meta["line_count"] = len(keep_lines)
            meta["lines_sha256"] = hashlib.sha256(data).hexdigest()
            meta.setdefault("redactions", []).append({"participant_id": pid})
            replace_file(corrections_dir(vault) / "base.json", (dumps(meta) + "\n").encode("utf-8"))
            counts["base_lines"] += len(gone_base)
        keep_events = [
            x
            for x, e in zip(raw_events, parsed, strict=True)
            if (e.get("target") or {}).get("line_id") not in gone
        ]
        if len(keep_events) != len(raw_events):
            replace_file(jpath, "".join(x + "\n" for x in keep_events).encode("utf-8"))
            counts["corrections"] += len(raw_events) - len(keep_events)
        labels_path = corrections_dir(vault) / LABELS_FILE
        if labels_path.exists():
            # ``gone`` is empty when resuming after the lines were rewritten; the marker
            # remembers which lines these were.
            marked = set(json.loads((vault.root / MARKER).read_text("utf-8")).get("lines", []))
            kept, total = _without_labels(vault, gone | marked)
            data = "".join(x + "\n" for x in kept).encode("utf-8")
            if data != labels_path.read_bytes():
                replace_file(labels_path, data)
                counts["label_events"] += total - len(kept)
    derived = vault.root / DERIVED_DIR
    if derived.exists():
        counts["derived_files"] += sum(1 for p in derived.rglob("*") if p.is_file())
        _rmtree_derived(derived)
    # Audio, last among evidence: until now a crash leaves it in place.
    audio = vault.root / "audio" / pid
    if audio.exists():
        counts["audio_files"] += sum(1 for p in audio.rglob("*") if p.is_file())
        shutil.rmtree(audio)
    manifest = vault.read_manifest()
    before = len(manifest.get("tracks", []))
    manifest["tracks"] = [t for t in manifest.get("tracks", []) if t["participant_id"] != pid]
    for p in manifest.get("participants", []):
        if p["id"] == pid:
            p.setdefault("data_deleted_utc", iso_utc(clock.utc_now()))
    vault.write_manifest(manifest)
    counts["tracks"] += before - len(manifest["tracks"])
    return dict(counts)


def _rmtree_derived(path: Path) -> None:
    """``run.json`` files go last: a run without one is never read again, so a half
    deleted run could otherwise look like a run without results."""
    for f in sorted(path.rglob("*"), key=lambda p: (p.name == "run.json", str(p))):
        if f.is_file():
            f.unlink()
    for d in sorted((p for p in path.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
        d.rmdir()
    path.rmdir()


def load_base_unchecked(vault: SessionVault):
    """(base meta, lines path, lines) without the checksum check: used only by the
    participant deletion, which may be resuming after it rewrote the lines."""
    meta_path = corrections_dir(vault) / "base.json"
    if not meta_path.exists():
        return None
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    path = corrections_dir(vault) / meta["lines_file"]
    return meta, path, [json.loads(x) for x in _jsonl(path)]


def execute_delete_participant(
    plan: Plan,
    chronicle: Chronicle,
    clock: Clock,
    author: str,
    *,
    reason: str = "",
    confirm_title: str | None = None,
    resume: bool = False,
) -> dict[str, int]:
    """Remove one participant's speech from a session (the sanctioned rewrite).

    Writes a marker first; if interrupted, ``resume=True`` finishes the same job.
    """
    from historia.review.effective import export_effective
    from historia.review.session import ReviewSession
    from historia.storage.atomic import replace_file
    from historia.storage.journal import dumps
    from historia.transcription.export import ExportError, export_transcript

    pid = plan.target["participant_id"]
    vault = chronicle.open_session_vault(plan.session_id)
    title = vault.read_manifest().get("title") or vault.id
    if (confirm_title or "").strip() != title:
        raise ManageError(f"type the session title ({title}) to confirm")
    if not author.strip():
        raise ManageError("deletions need a name")
    marker = pending_participant_deletion(vault)
    session_lock = SessionLock(vault.root)
    if not session_lock.try_acquire(timeout=1.0):
        raise ManageError("the session is in use (recording, recovery, or transcription)")
    corrections_dir(vault).mkdir(exist_ok=True)
    review_lock = SessionLock(corrections_dir(vault))
    try:
        if not review_lock.try_acquire(timeout=0.5):
            raise ManageError("the session is open in the Review tab; close it first")
        if marker is None:
            if resume:
                raise ManageError("there is no interrupted deletion to resume")
            fresh = plan_delete_participant(vault, pid)
            _same(plan, fresh)
            tracks = [
                t["id"] for t in vault.read_manifest()["tracks"] if t["participant_id"] == pid
            ]
            gone_lines = sorted(_participant_scope(vault, pid)["gone_lines"])
            replace_file(
                vault.root / MARKER,
                (
                    dumps(
                        {
                            "participant_id": pid,
                            "tracks": tracks,
                            "lines": gone_lines,
                            "started_utc": iso_utc(clock.utc_now()),
                            "by": author,
                            "fingerprint": plan.fingerprint,
                        }
                    )
                    + "\n"
                ).encode("utf-8"),
            )
        elif marker["participant_id"] != pid:
            raise ManageError("another participant's deletion is unfinished; resume that first")
        counts = _participant_steps(vault, pid, clock, author, reason)
    finally:
        review_lock.release()
        session_lock.release()
    # Lines elsewhere attributed to this person leave the corrected transcript.
    with ReviewSession(vault, clock) as review:
        for line in review.lines():
            if line.participant_id == pid and line.excluded is None:
                review.exclude(
                    line.id, "non_participant", author, reason="participant's data deleted"
                )
                counts["lines_excluded"] = counts.get("lines_excluded", 0) + 1
    for f in _files(vault.root, "transcript"):
        f.unlink()
    try:
        export_transcript(vault, clock, chronicle_name=chronicle.name)
        with ReviewSession(vault, clock) as review:
            if review.base is not None:
                export_effective(review, clock, chronicle.name)
    except ExportError:
        pass
    vault.audit(
        {
            "event": "participant_data_deleted",
            "utc": iso_utc(clock.utc_now()),
            "offset_ns": None,
            "session_id": vault.id,
            "by": author,
            "participant_id": pid,
            "counts": counts,
        }
    )
    _log(chronicle, clock, plan, author, reason)
    (vault.root / MARKER).unlink(missing_ok=True)
    return counts


def deletion_log(chronicle: Chronicle) -> list[dict[str, Any]]:
    from historia.storage.journal import read_jsonl

    return read_jsonl(chronicle.root / DELETIONS_FILE).records


__all__ = [
    "EXPORT_PARTS",
    "Item",
    "ManageError",
    "Plan",
    "deletion_log",
    "execute_delete",
    "execute_export",
    "execute_delete_participant",
    "pending_participant_deletion",
    "plan_delete_participant",
    "plan_delete_derived",
    "plan_delete_skill_run",
    "skill_runs",
    "plan_delete_run",
    "plan_delete_session",
    "plan_export",
]
