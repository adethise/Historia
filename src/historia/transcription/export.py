"""Transcript assembly and export: ``transcript/segments.jsonl`` and ``transcript.md``.

The transcript is a projection of one completed STT run: it can be rebuilt at any
time and is replaced atomically, while the run's raw output stays untouched.

Every segment carries (vision.md acceptance scenario 6): its speaker's stable
participant ID, Discord user ID and display-name snapshot; start and end as session
offsets, recording-relative time and UTC; its source track; and every source chunk
with the exact sample span. Segments from different speakers that overlap in time
are kept and cross-referenced (``overlaps_with``), never collapsed.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.storage.atomic import replace_file
from historia.storage.journal import dumps
from historia.storage.vault import SessionVault

SCHEMA_VERSION = 1
MERGE_GAP_NS = 2_000_000_000  # Markdown only: join same-speaker lines < 2 s apart


class ExportError(Exception):
    pass


def _parse_utc(text: str | None) -> datetime | None:
    if not text:
        return None
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def _clock_anchor(manifest: dict[str, Any]) -> tuple[int, datetime | None]:
    """(offset_ns, utc) of a moment known in both time domains."""
    started = _parse_utc(manifest.get("recording_started_utc"))
    if started is not None and manifest.get("recording_started_offset_ns") is not None:
        return int(manifest["recording_started_offset_ns"]), started
    return 0, _parse_utc(manifest.get("created_utc"))


def hms(ns: int) -> str:
    total = max(0, ns) // 1_000_000_000
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def assemble(
    vault: SessionVault, run_id: str | None = None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    manifest = vault.read_manifest()
    run_id = run_id or manifest.get("current_stt_run")
    if not run_id:
        raise ExportError("this session has no completed transcription run")
    run_dir = vault.root / "stt" / run_id
    run_meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    if run_meta.get("status") != "completed":
        raise ExportError(f"run {run_id} is {run_meta.get('status')}, not completed")
    seg_path = run_dir / "segments.jsonl"
    raw = (
        [json.loads(x) for x in seg_path.read_text(encoding="utf-8").splitlines() if x.strip()]
        if seg_path.exists()
        else []
    )

    rec_offset = manifest.get("recording_started_offset_ns") or 0
    anchor_ns, anchor_utc = _clock_anchor(manifest)

    def utc(ns: int) -> str | None:
        if anchor_utc is None:
            return None
        return iso_utc(anchor_utc + timedelta(microseconds=(ns - anchor_ns) // 1000))

    raw.sort(key=lambda s: (s["start_offset_ns"], s["end_offset_ns"], s["participant_id"]))
    segments = []
    for s in raw:
        conf = math.exp(s["avg_logprob"]) if s.get("avg_logprob") is not None else None
        segments.append(
            {
                "schema_version": SCHEMA_VERSION,
                "id": s["id"],
                "session_id": vault.id,
                "stt_run_id": run_id,
                "speaker": {
                    "participant_id": s["participant_id"],
                    "discord_user_id": s.get("discord_user_id"),
                    "display_name": s.get("display_name"),
                },
                "start_offset_ns": s["start_offset_ns"],
                "end_offset_ns": s["end_offset_ns"],
                "start_recording_ns": s["start_offset_ns"] - rec_offset,
                "end_recording_ns": s["end_offset_ns"] - rec_offset,
                "start_utc": utc(s["start_offset_ns"]),
                "end_utc": utc(s["end_offset_ns"]),
                "text": s["text"],
                "language": s.get("language"),
                "confidence": round(min(1.0, conf), 4) if conf is not None else None,
                "avg_logprob": s.get("avg_logprob"),
                "no_speech_prob": s.get("no_speech_prob"),
                "source": {
                    "track_id": s["track_id"],
                    "chunks": s["source"],
                    "stt_raw": f"stt/{run_id}/{s['raw_ref']}",
                },
                "words": s.get("words", []),
                "overlaps_with": [],
            }
        )
    # Cross-reference overlaps between different speakers (sorted by start).
    for i, a in enumerate(segments):
        for b in segments[i + 1 :]:
            if b["start_offset_ns"] >= a["end_offset_ns"]:
                break
            if b["speaker"]["participant_id"] != a["speaker"]["participant_id"]:
                a["overlaps_with"].append(b["id"])
                b["overlaps_with"].append(a["id"])
    return {"manifest": manifest, "run": run_meta}, segments


def _md_escape(text: str) -> str:
    out = text
    for ch in ("\\", "`", "*", "_", "[", "]", "<", ">", "#", "|"):
        out = out.replace(ch, "\\" + ch)
    return out


def render_markdown(
    context: dict[str, Any], segments: list[dict[str, Any]], chronicle_name: str = ""
) -> str:
    m, run = context["manifest"], context["run"]
    rec_offset = m.get("recording_started_offset_ns") or 0
    lines = [f"# {_md_escape(m.get('title', 'Untitled session'))}", ""]
    meta = []
    if chronicle_name:
        meta.append(f"Chronicle: {_md_escape(chronicle_name)}")
    if m.get("recording_started_utc"):
        meta.append(f"Recorded: {m['recording_started_utc'][:16].replace('T', ' ')} UTC")
    if m.get("stopped_offset_ns") is not None:
        meta.append(f"Length: {hms(m['stopped_offset_ns'] - rec_offset)}")
    if m.get("discord", {}).get("channel_name"):
        meta.append(f"Channel: {_md_escape(m['discord']['channel_name'])}")
    lines += [" · ".join(meta), ""] if meta else []
    if m.get("state") == "interrupted" or m.get("stop_reason") not in (
        None,
        "operator",
        "shutdown",
    ):
        reason = (m.get("stop_reason") or "unknown").replace("_", " ")
        lines += [
            f"> **Note:** this recording ended unexpectedly ({reason}). "
            "Everything captured before that point is included.",
            "",
        ]
    recorded = [
        p
        for p in m.get("participants", [])
        if any(t["participant_id"] == p["id"] for t in m.get("tracks", []))
    ]
    not_recorded = [
        p for p in m.get("participants", []) if p not in recorded and not p.get("is_bot")
    ]
    if recorded:
        lines.append(
            "Speakers recorded: " + ", ".join(_md_escape(p["display_name"]) for p in recorded)
        )
    if not_recorded:
        lines.append(
            "Not recorded: "
            + ", ".join(
                f"{_md_escape(p['display_name'])} ({p.get('consent', 'pending')})"
                for p in not_recorded
            )
        )
    stt = run.get("stt", {})
    lines += [
        f"Transcribed by: {stt.get('provider', '?')} {stt.get('model', '')} "
        f"(run {run['id'][:8]}); times are from the start of recording.",
        "",
        "---",
        "",
    ]
    # Merge consecutive same-speaker segments for reading; JSONL keeps them apart.
    blocks: list[dict[str, Any]] = []
    for s in segments:
        last = blocks[-1] if blocks else None
        if (
            last
            and last["pid"] == s["speaker"]["participant_id"]
            and s["start_offset_ns"] - last["end"] < MERGE_GAP_NS
            and not s["overlaps_with"]
            and not last["overlap"]
        ):
            last["text"] += " " + s["text"]
            last["end"] = max(last["end"], s["end_offset_ns"])
            continue
        blocks.append(
            {
                "pid": s["speaker"]["participant_id"],
                "name": s["speaker"]["display_name"] or s["speaker"]["participant_id"],
                "start": s["start_offset_ns"],
                "end": s["end_offset_ns"],
                "text": s["text"],
                "overlap": bool(s["overlaps_with"]),
            }
        )
    for b in blocks:
        mark = " ⇄" if b["overlap"] else ""
        lines.append(
            f"**[{hms(b['start'] - rec_offset)}] {_md_escape(b['name'])}:**{mark} "
            f"{_md_escape(b['text'])}"
        )
        lines.append("")
    if not blocks:
        lines += ["*(no speech was transcribed)*", ""]
    lines += [
        "---",
        "",
        "⇄ marks speech that overlapped another speaker. "
        "Source spans for every line are in segments.jsonl.",
    ]
    return "\n".join(lines) + "\n"


def export_transcript(
    vault: SessionVault, clock: Clock, *, run_id: str | None = None, chronicle_name: str = ""
) -> Path:
    """Write transcript/segments.jsonl, transcript.md, and export.json. Returns the dir."""
    context, segments = assemble(vault, run_id)
    out = vault.root / "transcript"
    out.mkdir(exist_ok=True)
    replace_file(out / "segments.jsonl", "".join(dumps(s) + "\n" for s in segments).encode("utf-8"))
    replace_file(
        out / "transcript.md", render_markdown(context, segments, chronicle_name).encode("utf-8")
    )
    speakers = sorted({s["speaker"]["participant_id"] for s in segments})
    replace_file(
        out / "export.json",
        (
            dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "session_id": vault.id,
                    "stt_run_id": context["run"]["id"],
                    "generated_utc": iso_utc(clock.utc_now()),
                    "segment_count": len(segments),
                    "speaker_count": len(speakers),
                    "files": ["segments.jsonl", "transcript.md"],
                }
            )
            + "\n"
        ).encode("utf-8"),
    )
    return out
