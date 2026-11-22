"""Transcript assembly and export: ``transcript/segments.jsonl`` and ``transcript.md``.

The transcript is a projection of one completed STT run: it can be rebuilt at any
time and is replaced atomically, while the run's raw output stays untouched.

Every segment carries (vision.md acceptance scenario 6): its speaker's stable
participant ID, Discord user ID and display-name snapshot; start and end as session
offsets, recording-relative time and UTC; its source track; and every source chunk
with the exact sample span. Segments from different speakers that overlap in time
are kept and cross-referenced (``overlaps_with``), never collapsed.

Whisper decodes the speech that voice-activity detection keeps as one joined
stream, so a single STT segment can span pauses of tens of seconds (ADR 0008).
The transcript therefore splits an STT segment into lines wherever its words are
at least ``SPLIT_GAP_NS`` apart. Each line keeps a link to the STT segment it
came from (``stt_segment_id``); the run's own output is never changed.
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.models import ns_to_samples
from historia.storage.atomic import replace_file
from historia.storage.journal import dumps
from historia.storage.vault import SessionVault

SCHEMA_VERSION = 1
MERGE_GAP_NS = 2_000_000_000  # Markdown only: join same-speaker lines < 2 s apart
SPLIT_GAP_NS = 1_500_000_000  # a pause this long between two words starts a new line
# A word "lasting" longer than this has had silence folded into its end where VAD
# joined two speech stretches; for line boundaries its end is capped here.
MAX_WORD_NS = 2_000_000_000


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


def utc_converter(manifest: dict[str, Any]) -> Callable[[int], str | None]:
    """Session offset (ns) -> UTC ISO-8601, from the manifest's clock anchor."""
    anchor_ns, anchor_utc = _clock_anchor(manifest)

    def utc(ns: int) -> str | None:
        if anchor_utc is None:
            return None
        return iso_utc(anchor_utc + timedelta(microseconds=(ns - anchor_ns) // 1000))

    return utc


def hms(ns: int) -> str:
    total = max(0, ns) // 1_000_000_000
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def split_segment(seg: dict[str, Any]) -> list[dict[str, Any]]:
    """Lines of one STT segment: split wherever its words pause >= ``SPLIT_GAP_NS``.

    Returns dicts with ``id``, ``start_offset_ns``, ``end_offset_ns``, ``text``,
    ``words`` and ``chunks`` (exact source spans). An unsplit segment keeps its ID
    and text; split lines get IDs derived from it, and their text is their words.
    """
    words = seg.get("words") or []
    whole = {
        "id": seg["id"],
        "start_offset_ns": seg["start_offset_ns"],
        "end_offset_ns": seg["end_offset_ns"],
        "text": seg["text"],
        "words": words,
        "chunks": seg["source"],
    }
    if not words:
        return [whole]

    def capped_end(w: dict[str, Any]) -> int:
        return min(w["end_offset_ns"], w["start_offset_ns"] + MAX_WORD_NS)

    groups: list[list[dict[str, Any]]] = [[]]
    group_end = 0
    for w in words:
        if groups[-1] and w["start_offset_ns"] - group_end >= SPLIT_GAP_NS:
            groups.append([])
        if not groups[-1]:
            group_end = capped_end(w)
        groups[-1].append(w)
        group_end = max(group_end, capped_end(w))

    # A pause cannot fall inside a word: when a line would start with a word piece
    # ("'on" after "qu"), the piece before it moves to that line too. Its timestamp
    # is the unreliable one, so the line still starts at its first own word.
    moved = [0] * len(groups)
    for i in range(len(groups) - 1, 0, -1):
        while groups[i] and groups[i - 1] and not groups[i][0]["text"][:1].isspace():
            groups[i].insert(0, groups[i - 1].pop())
            moved[i] += 1
    kept = [(g, m) for g, m in zip(groups, moved, strict=True) if g]
    if len(kept) == 1 and kept[0][1] == 0:
        return [whole]
    seg_start, seg_end = seg["start_offset_ns"], seg["end_offset_ns"]
    lines = []
    base = uuid.UUID(seg["id"])
    groups = [g for g, _ in kept]
    for i, (group, k) in enumerate(kept):
        own = group[min(k, len(group) - 1)]  # first word not moved in from before
        start = max(seg_start, min(seg_end, own["start_offset_ns"]))
        # A line followed by a pause ends at its (capped) last word; the final line
        # keeps the segment's own end.
        last = i == len(groups) - 1
        end = seg_end if last else max(capped_end(w) for w in group)
        end = max(start, min(seg_end, end))
        lines.append(
            {
                "id": str(uuid.uuid5(base, f"line-{i}")),
                "start_offset_ns": start,
                "end_offset_ns": end,
                "text": "".join(w["text"] for w in group).strip(),
                "words": group,
                "chunks": _sub_chunks(seg, start, end),
            }
        )
    return lines


def _sub_chunks(seg: dict[str, Any], start_ns: int, end_ns: int) -> list[dict[str, Any]]:
    """The part of ``seg``'s source chunk spans that covers ``[start_ns, end_ns)``.

    A track's chunks are contiguous, so each chunk's absolute start follows from the
    previous chunk's span within the segment.
    """
    source = seg["source"]
    if not source:
        return []
    lo, hi = ns_to_samples(start_ns), max(ns_to_samples(end_ns), ns_to_samples(start_ns) + 1)
    out = []
    chunk_start = seg["start_sample"] - source[0]["start_sample_in_chunk"]
    for c in source:
        a = max(lo, chunk_start + c["start_sample_in_chunk"])
        b = min(hi, chunk_start + c["end_sample_in_chunk"])
        if b > a:
            out.append(
                c
                | {"start_sample_in_chunk": a - chunk_start, "end_sample_in_chunk": b - chunk_start}
            )
        chunk_start += c["end_sample_in_chunk"]
    return out or [dict(source[0])]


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
    utc = utc_converter(manifest)

    segments = []
    for s in raw:
        conf = math.exp(s["avg_logprob"]) if s.get("avg_logprob") is not None else None
        for line in split_segment(s):
            start, end = line["start_offset_ns"], line["end_offset_ns"]
            segments.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "id": line["id"],
                    "session_id": vault.id,
                    "stt_run_id": run_id,
                    "stt_segment_id": s["id"],
                    "speaker": {
                        "participant_id": s["participant_id"],
                        "discord_user_id": s.get("discord_user_id"),
                        "display_name": s.get("display_name"),
                    },
                    "start_offset_ns": start,
                    "end_offset_ns": end,
                    "start_recording_ns": start - rec_offset,
                    "end_recording_ns": end - rec_offset,
                    "start_utc": utc(start),
                    "end_utc": utc(end),
                    "text": line["text"],
                    "language": s.get("language"),
                    "confidence": round(min(1.0, conf), 4) if conf is not None else None,
                    "avg_logprob": s.get("avg_logprob"),
                    "no_speech_prob": s.get("no_speech_prob"),
                    "source": {
                        "track_id": s["track_id"],
                        "chunks": line["chunks"],
                        "stt_raw": f"stt/{run_id}/{s['raw_ref']}",
                    },
                    "words": line["words"],
                    "overlaps_with": [],
                }
            )
    segments.sort(
        key=lambda x: (x["start_offset_ns"], x["end_offset_ns"], x["speaker"]["participant_id"])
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
    context: dict[str, Any],
    segments: list[dict[str, Any]],
    chronicle_name: str = "",
    notes: list[str] | None = None,
    source_file: str = "segments.jsonl",
) -> str:
    """``notes`` are extra header lines (e.g. the review revision of a corrected export)."""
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
        *(notes or []),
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
        f"Source spans for every line are in {source_file}.",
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
