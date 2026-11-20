"""Startup recovery for sessions a crash left in a non-terminal state.

For each session that is not locked by a live recorder:

- ``recording`` / ``finalizing``:
  - verify every indexed chunk against its checksum;
  - adopt committed chunk files the index never recorded (crash between rename
    and journal append);
  - salvage each ``.partial`` chunk up to its last complete Ogg page into its final
    name. The ``.partial`` itself is never deleted: it is raw evidence;
  - close open tracks and intervals, and finalize the session ``interrupted`` with
    ``stop_reason = app_crash``.
- ``connected`` / ``ready``: nothing was recorded; the session returns to
  ``draft``.

Recovered or adopted chunks are journalled with ``status = recovered``. Because a
track's chunks are contiguous by construction, a chunk with no index entry starts
where the previous one ended; this is flagged ``start_inferred``. Every action is
written to ``audit.jsonl``. Running recovery twice changes nothing the second time.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from historia.capture.ogg import read_pages, salvage_opus
from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.core.models import (
    ChunkRecord,
    ChunkStatus,
    StopReason,
    TrackCloseReason,
    samples_to_ns,
)
from historia.storage.atomic import sha256_file, write_new_file
from historia.storage.chronicle import Chronicle, SessionSummary
from historia.storage.lock import SessionLock
from historia.storage.vault import CHUNK_SUFFIX, TRACK_META, SessionVault

CAPTURE_INCOMPLETE = {"recording", "finalizing", "unreadable"}
NEVER_RECORDED = {"connected", "ready"}


@dataclass
class RecoveryReport:
    session_id: str
    title: str = ""
    previous_state: str = ""
    new_state: str = ""
    skipped: str | None = None
    verified: int = 0
    failed: list[str] = field(default_factory=list)
    adopted: list[str] = field(default_factory=list)
    salvaged: list[tuple[str, int]] = field(default_factory=list)
    unsalvageable: list[str] = field(default_factory=list)
    torn_journals: list[str] = field(default_factory=list)

    @property
    def recovered_samples(self) -> int:
        return sum(n for _, n in self.salvaged)


def sessions_needing_recovery(chronicle: Chronicle) -> list[SessionSummary]:
    return [s for s in chronicle.list_sessions() if s.state in CAPTURE_INCOMPLETE | NEVER_RECORDED]


def recover_all(
    chronicle: Chronicle, clock: Clock, lock_timeout: float = 3.0
) -> list[RecoveryReport]:
    return [
        recover_session(chronicle, s.id, clock, lock_timeout=lock_timeout)
        for s in sessions_needing_recovery(chronicle)
    ]


def _manifest_from_audit(vault: SessionVault) -> dict[str, Any]:
    """Minimal manifest rebuilt from the audit journal when manifest.json is unusable."""
    events = vault.read_audit().records
    created = next((e for e in events if e["event"] == "session_created"), {})
    participants: dict[str, dict[str, Any]] = {}
    for e in events:
        if e["event"] == "participant_added":
            participants[e["participant_id"]] = {
                "id": e["participant_id"],
                "discord_user_id": e.get("discord_user_id"),
                "display_name": e.get("display_name"),
                "consent": "pending",
                "consent_history": [],
                "intervals": [],
            }
        elif e["event"] == "consent_changed" and e.get("participant_id") in participants:
            participants[e["participant_id"]]["consent"] = e.get("to")
    return {
        "schema_version": 1,
        "id": vault.id,
        "title": created.get("title", ""),
        "state": "unreadable",
        "created_utc": created.get("utc", ""),
        "participants": list(participants.values()),
        "tracks": [],
        "faults": ["manifest.json unreadable; rebuilt from audit.jsonl"],
    }


def _read_manifest(vault: SessionVault) -> dict[str, Any]:
    try:
        return vault.read_manifest()
    except (OSError, ValueError):
        return _manifest_from_audit(vault)


def recover_session(
    chronicle: Chronicle, session_id: str, clock: Clock, lock_timeout: float = 3.0
) -> RecoveryReport:
    vault = SessionVault(chronicle.sessions_dir / session_id)
    report = RecoveryReport(session_id=session_id)
    lock = SessionLock(vault.root)
    if not lock.try_acquire(timeout=lock_timeout):
        report.skipped = "in use by a running recorder"
        return report
    try:
        manifest = _read_manifest(vault)
        report.title = str(manifest.get("title", ""))
        report.previous_state = str(manifest.get("state", "unreadable"))
        now = iso_utc(clock.utc_now())

        def audit(event: str, **fields: Any) -> None:
            vault.audit(
                {
                    "event": event,
                    "utc": now,
                    "offset_ns": None,
                    "session_id": session_id,
                    "by": "recovery",
                    **fields,
                }
            )

        if report.previous_state in NEVER_RECORDED:
            manifest["state"] = report.new_state = "draft"
            audit(
                "state_changed",
                **{"from": report.previous_state, "to": "draft"},
                reason="application ended before recording",
            )
            vault.write_manifest(manifest)
            return report
        if report.previous_state not in CAPTURE_INCOMPLETE:
            report.skipped = f"nothing to recover (state {report.previous_state})"
            report.new_state = report.previous_state
            return report

        tracks = [
            _recover_track(vault, pid, tid, d, report, now) for pid, tid, d in vault.track_dirs()
        ]
        stopped = max((t["end_offset_ns"] or 0 for t in tracks), default=None)
        for p in manifest.get("participants", []):
            for interval in p.get("intervals", []):
                if interval.get("left_offset_ns") is None and stopped is not None:
                    interval["left_offset_ns"] = max(stopped, interval["joined_offset_ns"])
                    interval["left_inferred"] = True
        manifest.update(
            state="interrupted",
            stop_reason=manifest.get("stop_reason") or StopReason.APP_CRASH.value,
            stopped_offset_ns=manifest.get("stopped_offset_ns") or stopped,
            tracks=tracks,
            integrity={"verified_chunks": report.verified, "failed_chunks": report.failed},
            recovery={
                "recovered_utc": now,
                "previous_state": report.previous_state,
                "adopted_chunks": report.adopted,
                "salvaged_chunks": [{"path": p, "samples": n} for p, n in report.salvaged],
                "unsalvageable_partials": report.unsalvageable,
                "torn_journals": report.torn_journals,
            },
        )
        report.new_state = "interrupted"
        if report.previous_state == "recording":
            audit("state_changed", **{"from": "recording", "to": "finalizing"}, reason="recovery")
        audit("state_changed", **{"from": "finalizing", "to": "interrupted"}, reason="recovery")
        audit(
            "recovered",
            verified_chunks=report.verified,
            failed_chunks=len(report.failed),
            adopted_chunks=len(report.adopted),
            salvaged_chunks=len(report.salvaged),
            unsalvageable_partials=len(report.unsalvageable),
        )
        vault.write_manifest(manifest)
        return report
    finally:
        lock.release()


def _recover_track(
    vault: SessionVault, pid: str, tid: str, d: Path, report: RecoveryReport, now: str
) -> dict[str, Any]:
    meta_path = d / TRACK_META
    try:
        meta: dict[str, Any] = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {
            "id": tid,
            "participant_id": pid,
            "participation_interval_id": None,
            "start_sample": None,
            "start_offset_ns": None,
            "opened_utc": "",
            "end_sample": None,
            "end_offset_ns": None,
            "close_reason": None,
            "stats": {},
        }

    journal = vault.read_chunks(pid, tid)
    if journal.torn_tail or journal.bad_lines:
        report.torn_journals.append(vault.relative(d / "chunks.jsonl"))
    chunks: dict[int, dict[str, Any]] = {}
    for rec in journal.records:
        chunks.setdefault(int(rec["seq"]), rec)
    for rec in chunks.values():
        if vault.verify_chunk(rec):
            report.verified += 1
        else:
            report.failed.append(rec["path"])

    new: list[tuple[int, Path, bytes, int]] = []  # seq, final path, bytes-to-write, samples
    indexed = {rec["path"] for rec in chunks.values()}
    for f in sorted(d.glob(f"*{CHUNK_SUFFIX}")):
        if vault.relative(f) in indexed or not f.stem.isdigit():
            continue
        pages = read_pages(f.read_bytes())
        if len(pages) >= 3:
            new.append((int(f.stem), f, b"", pages[-1].granule))
            report.adopted.append(vault.relative(f))
    for p in sorted(d.glob(f"*{CHUNK_SUFFIX}.partial")):
        final = p.with_name(p.name.removesuffix(".partial"))
        if final.exists():
            continue  # committed or salvaged earlier; the partial is kept as evidence
        salvaged = salvage_opus(p.read_bytes())
        if salvaged is None:
            report.unsalvageable.append(vault.relative(p))
            continue
        data, samples = salvaged
        new.append((int(final.stem), final, data, samples))

    start = meta.get("start_sample")
    prev_end = start
    for seq in sorted(set(chunks) | {n[0] for n in new}):
        if seq in chunks:
            rec = chunks[seq]
            prev_end = rec["start_sample"] + rec["sample_count"]
            continue
        _, final, data, samples = next(n for n in new if n[0] == seq)
        if data:
            write_new_file(final, data)
            report.salvaged.append((vault.relative(final), samples))
        chunk_start = prev_end if prev_end is not None else 0
        record = ChunkRecord(
            id=new_id(),
            track_id=tid,
            seq=seq,
            path=vault.relative(final),
            start_sample=chunk_start,
            sample_count=samples,
            start_offset_ns=samples_to_ns(chunk_start),
            duration_ns=samples_to_ns(samples),
            byte_length=final.stat().st_size,
            sha256=sha256_file(final),
            packet_count=0,
            silence_frames=0,
            status=ChunkStatus.RECOVERED,
            committed_utc=now,
            start_inferred=True,
        )
        vault.record_chunk(pid, tid, record)
        chunks[seq] = record.to_dict()
        prev_end = chunk_start + samples

    ordered = [chunks[s] for s in sorted(chunks)]
    if meta.get("start_sample") is None and ordered:
        meta["start_sample"] = ordered[0]["start_sample"]
        meta["start_offset_ns"] = ordered[0]["start_offset_ns"]
    if meta.get("end_sample") is None:
        end = prev_end if prev_end is not None else meta.get("start_sample")
        meta["end_sample"] = end
        meta["end_offset_ns"] = samples_to_ns(end) if end is not None else None
        meta["close_reason"] = TrackCloseReason.RECOVERED.value
        vault.write_track_meta(pid, tid, meta)
    return {**meta, "chunks": ordered}
