"""The effective (corrected) transcript and its export (ADR 0009).

The effective transcript is the reference for later information extraction
(Phase 3+). Exports are rebuildable projections written next to the untouched raw
ones::

    transcript/effective.jsonl   one corrected line per record
    transcript/effective.md      readable corrected transcript
    transcript/effective.json    base id, revision, journal hash, counts

Every effective line keeps its way back to the evidence: base line, STT segment,
raw STT pointer, the track it was heard on, and that track's chunks cut to the
corrected bounds. Excluded lines (bleed, voices that are not participants, noise)
are left out of the export and only counted.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.models import ns_to_samples
from historia.review.fold import EffectiveLine
from historia.review.session import ReviewSession
from historia.storage.atomic import replace_file
from historia.storage.journal import dumps
from historia.transcription.audio import overlapping
from historia.transcription.export import render_markdown, utc_converter

SCHEMA_VERSION = 1


def chunk_spans(chunks: list[dict[str, Any]], start_ns: int, end_ns: int) -> list[dict[str, Any]]:
    """The track chunks covering ``[start_ns, end_ns)``, each with its sample span."""
    lo = ns_to_samples(start_ns)
    hi = max(ns_to_samples(end_ns), lo + 1)
    return [
        {
            "chunk_id": c["id"],
            "path": c["path"],
            "start_sample_in_chunk": max(lo, c["start_sample"]) - c["start_sample"],
            "end_sample_in_chunk": min(hi, c["start_sample"] + c["sample_count"])
            - c["start_sample"],
        }
        for c in overlapping(chunks, lo, hi)
    ]


def raw_words(line: EffectiveLine) -> list[dict[str, Any]]:
    """The STT words (with their original timings) that fall inside the line's bounds."""
    return [
        w
        for w in line.base.get("words") or []
        if line.start_offset_ns <= w["start_offset_ns"] < line.end_offset_ns
    ]


def effective_records(review: ReviewSession) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``(records, summary)`` for the review's current revision."""
    m = review.manifest
    rec_offset = m.get("recording_started_offset_ns") or 0
    utc = utc_converter(m)
    people = {p["id"]: p for p in m.get("participants", [])}
    track_owner = {t["id"]: t["participant_id"] for t in m.get("tracks", [])}
    visible = review.lines()
    kept = [x for x in visible if x.excluded is None]
    records = []
    for line in kept:
        b = line.base
        person = people.get(line.participant_id, {})
        records.append(
            {
                "schema_version": SCHEMA_VERSION,
                "id": line.id,
                "session_id": review.vault.id,
                "review_base_id": review.base.id if review.base else None,
                "revision": review.revision,
                "base_line_id": line.base_line_id,
                "parent_line_id": line.parent_id,
                "stt_run_id": b["stt_run_id"],
                "stt_segment_id": b["stt_segment_id"],
                "speaker": {
                    "participant_id": line.participant_id,
                    "discord_user_id": person.get("discord_user_id"),
                    "display_name": person.get("display_name"),
                },
                "start_offset_ns": line.start_offset_ns,
                "end_offset_ns": line.end_offset_ns,
                "start_recording_ns": line.start_offset_ns - rec_offset,
                "end_recording_ns": line.end_offset_ns - rec_offset,
                "start_utc": utc(line.start_offset_ns),
                "end_utc": utc(line.end_offset_ns),
                "text": line.text,
                "raw_text": line.raw_text,
                "corrected": line.corrected,
                "reviewed": line.reviewed,
                "unclear": line.unclear,
                "correction_ids": list(line.correction_ids),
                "language": b.get("language"),
                "confidence": b.get("confidence"),
                "source": {
                    "track_id": line.track_id,
                    "heard_on_participant_id": track_owner.get(line.track_id),
                    "chunks": chunk_spans(
                        review.track_chunks(line.track_id),
                        line.start_offset_ns,
                        line.end_offset_ns,
                    ),
                    "stt_raw": b["source"]["stt_raw"],
                },
                "raw_words": raw_words(line),
                "overlaps_with": [],
            }
        )
    for i, a in enumerate(records):
        for c in records[i + 1 :]:
            if c["start_offset_ns"] >= a["end_offset_ns"]:
                break
            if c["speaker"]["participant_id"] != a["speaker"]["participant_id"]:
                a["overlaps_with"].append(c["id"])
                c["overlaps_with"].append(a["id"])
    journal = review.journal.path
    summary = {
        "schema_version": SCHEMA_VERSION,
        "session_id": review.vault.id,
        "review_base_id": review.base.id if review.base else None,
        "stt_run_id": review.stt_run_id,
        "revision": review.revision,
        "journal_sha256": (
            hashlib.sha256(journal.read_bytes()).hexdigest() if journal.exists() else None
        ),
        "line_count": len(records),
        "corrected_lines": sum(1 for r in records if r["corrected"]),
        "reviewed_lines": sum(1 for r in records if r["reviewed"]),
        "unclear_lines": sum(1 for r in records if r["unclear"] is not None),
        "excluded_lines": [
            {"id": x.id, "reason": x.excluded} for x in visible if x.excluded is not None
        ],
        "conflicts": [
            {"seq": c.seq, "event_id": c.event_id, "reason": c.reason} for c in review.conflicts
        ],
    }
    return records, summary


def export_effective(review: ReviewSession, clock: Clock, chronicle_name: str = "") -> Path:
    """Write ``transcript/effective.{jsonl,md,json}``; returns the transcript dir."""
    records, summary = effective_records(review)
    summary["generated_utc"] = iso_utc(clock.utc_now())
    out = review.vault.root / "transcript"
    out.mkdir(exist_ok=True)
    replace_file(out / "effective.jsonl", "".join(dumps(r) + "\n" for r in records).encode())
    run_meta_path = review.vault.root / "stt" / review.stt_run_id / "run.json"
    run_meta = json.loads(run_meta_path.read_text(encoding="utf-8"))
    md_segments = [
        r
        | {
            "text": r["text"]
            + (" (unclear" + (f": {r['unclear']}" if r["unclear"] else "") + ")")
            * (r["unclear"] is not None)
        }
        for r in records
    ]
    excluded = len(summary["excluded_lines"])
    notes = [
        f"Corrected transcript: review revision {summary['revision']}"
        + (f", {summary['corrected_lines']} lines corrected" if summary["corrected_lines"] else "")
        + (f", {excluded} lines excluded" if excluded else "")
        + ". The uncorrected transcript is transcript.md."
    ]
    md = render_markdown(
        {"manifest": review.manifest, "run": run_meta},
        md_segments,
        chronicle_name,
        notes,
        source_file="effective.jsonl",
    )
    replace_file(out / "effective.md", md.encode("utf-8"))
    replace_file(out / "effective.json", (dumps(summary) + "\n").encode("utf-8"))
    return out
