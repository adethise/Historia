"""Transcript assembly and export: ``transcript/segments.jsonl`` and ``transcript.md``.

The transcript is a projection of one completed STT run: it can be rebuilt at any
time and is replaced atomically, while the run's raw output stays untouched.

Every segment carries (vision.md acceptance scenario 6): its speaker's stable
participant ID, Discord user ID and display-name snapshot; start and end as session
offsets, recording-relative time and UTC; its source track; and every source chunk
with the exact sample span. Segments from different speakers that overlap in time
are kept and cross-referenced (``overlaps_with``), never collapsed.

Whisper's segments are not sentences: one can span pauses of tens of seconds
(ADR 0008), and pauses inside speech cut sentences into fragments. Transcript
lines are therefore rebuilt per track from the words of all its STT segments,
following sentences (ADR 0012): a line ends at sentence-final punctuation or at a
pause of at least ``PAUSE_NS``, never inside a word, and a line longer than
``MAX_LINE_NS`` is split at its longest pause. Each line keeps links to the STT
segments it came from (``stt_segment_id``, ``stt_segment_ids``); the run's own
output is never changed.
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

SCHEMA_VERSION = 2  # 2: sentence lines that may join several STT segments (ADR 0012)
LINE_RULE = "sentence@1"
MERGE_GAP_NS = 2_000_000_000  # Markdown only: join same-speaker lines < 2 s apart
PAUSE_NS = 3_000_000_000  # a pause this long between two words ends a line
MAX_LINE_NS = 20_000_000_000  # a longer line is split at its longest pause
FRAGMENT_GAP_NS = 12_000_000_000  # a fragment joins its continuation across at most this
# A word "lasting" longer than this has had silence folded into its end where VAD
# joined two speech stretches; for line boundaries its end is capped here.
MAX_WORD_NS = 2_000_000_000
SENTENCE_END = (".", "?", "!", "…")
_OPENERS = ("«", "“", "(", "[", '"')  # a line never ends right after one of these
_CLOSERS = set("»”)]\"'.,;:!?…")  # a "word" made only of these belongs to the line before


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


def _capped_end(w: dict[str, Any]) -> int:
    return min(w["end_offset_ns"], w["start_offset_ns"] + MAX_WORD_NS)


def _ends_sentence(w: dict[str, Any]) -> bool:
    return w["text"].strip().rstrip("»”)]\"' ").endswith(SENTENCE_END)


def _sentence_done(cur: list[dict[str, Any]]) -> bool:
    """The words so far end a sentence ("bien !", or "bien !" then "»")."""
    for x in reversed(cur):
        text = x["w"]["text"].strip()
        if not text or not set(text) <= _CLOSERS - set(".?!…"):
            return _ends_sentence(x["w"])
    return False


def _is_piece(w: dict[str, Any]) -> bool:
    """A word that continues the one before it ("'on" after "qu")."""
    return bool(w["text"][:1]) and not w["text"][:1].isspace()


def _can_break_before(prev: dict[str, Any], item: dict[str, Any]) -> bool:
    """A line boundary may fall between the items ``prev`` and ``item``.

    Never inside a word ("qu" + "'on"), never before closing punctuation, and never
    right after an opening quote or bracket.
    """
    if item["piece"]:
        return False
    text = item["w"]["text"].strip()
    if text and set(text) <= _CLOSERS:
        return False
    return not prev["w"]["text"].strip().endswith(_OPENERS)


def _text(part: list[dict[str, Any]]) -> str:
    out = []
    for x in part:
        t = x["w"]["text"]
        out.append(t if x["piece"] or t[:1].isspace() else " " + t)
    return "".join(out).strip()


def _start(part: list[dict[str, Any]]) -> int:
    """Where a run of words starts: at its first word not moved in from before."""
    own = next((x for x in part if not x.get("moved")), part[0])
    return own["w"]["start_offset_ns"]


def _duration(part: list[dict[str, Any]]) -> int:
    return max(_capped_end(x["w"]) for x in part) - _start(part)


def _split_long(part: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split a line longer than ``MAX_LINE_NS`` at its longest pause (a pause after
    a comma counts a little more), recursively."""
    if len(part) < 2 or _duration(part) <= MAX_LINE_NS:
        return [part]
    best, best_score = None, -1
    for i in range(1, len(part)):
        prev, w = part[i - 1]["w"], part[i]["w"]
        if not _can_break_before(part[i - 1], part[i]):
            continue
        gap = w["start_offset_ns"] - _capped_end(prev)
        if prev["text"].strip().endswith((",", ";", ":")):
            gap += 500_000_000
        if gap > best_score:
            best, best_score = i, gap
    if best is None:
        return [part]
    return _split_long(part[:best]) + _split_long(part[best:])


def _is_fragment_of(g: list[dict[str, Any]], h: list[dict[str, Any]]) -> bool:
    """``g`` is a sentence fragment that ``h`` continues: at most two words without
    final punctuation, decoded in the same STT segment as ``h``'s lowercase start
    ("ça" … "va on a un score…"), close enough and short enough together."""
    if "solo" in g[0] or "solo" in h[0] or len(g) > 2 or _ends_sentence(g[-1]["w"]):
        return False
    if g[-1]["seg"] is not h[0]["seg"]:
        return False
    first = h[0]["w"]["text"].strip()[:1]
    gap = _start(h) - max(_capped_end(x["w"]) for x in g)
    return first.islower() and gap <= FRAGMENT_GAP_NS and _duration(g + h) <= MAX_LINE_NS


def track_lines(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lines of one track's STT segments (sorted by time), following sentences.

    Returns dicts with ``id``, ``segments`` (the STT segments it draws from, in
    order), ``start_offset_ns``, ``end_offset_ns``, ``text``, ``words`` and, when
    the line lies in one segment, ``chunks`` (exact source spans). A line that is
    exactly one STT segment keeps its ID and text; other lines get IDs derived from
    their first segment and first word.
    """
    # Each word remembers its segment and index there; a segment without word
    # timings is a line of its own.
    items: list[dict[str, Any]] = []
    for seg in segments:
        words = seg.get("words") or []
        if not words:
            items.append({"solo": seg})
            continue
        for i, w in enumerate(words):
            # Whisper words carry their leading space; a segment's first word starts
            # a word whatever its spelling.
            items.append({"w": w, "seg": seg, "i": i, "piece": i > 0 and _is_piece(w)})

    groups: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_end = 0
    for item in items:
        if "solo" in item:
            if cur:
                groups.append(cur)
                cur = []
            groups.append([item])
            continue
        w = item["w"]
        if cur:
            paused = w["start_offset_ns"] - cur_end >= PAUSE_NS
            if (_sentence_done(cur) or paused) and _can_break_before(cur[-1], item):
                groups.append(cur)
                cur = []
            elif paused:
                # A pause before a word piece ("'on" after "qu"): the stem moves to
                # the new line. Its timestamp is the unreliable one, so the line
                # still starts at its first own word.
                stem = cur.pop() | {"moved": True}
                if cur:
                    groups.append(cur)
                cur = [stem]
                cur_end = _capped_end(w)
        if not cur:
            cur_end = _capped_end(w)
        cur.append(item)
        cur_end = max(cur_end, _capped_end(w))
    if cur:
        groups.append(cur)

    merged: list[list[dict[str, Any]]] = []
    for g in groups:
        if merged and _is_fragment_of(merged[-1], g):
            g = merged.pop() + g
        merged.append(g)

    lines = []
    for group in merged:
        if "solo" in group[0]:
            lines.append(_line_from_segment(group[0]["solo"]))
            continue
        lines += [_line(part) for part in _split_long(group)]
    return lines


def _line_from_segment(seg: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": seg["id"],
        "segments": [seg],
        "start_offset_ns": seg["start_offset_ns"],
        "end_offset_ns": seg["end_offset_ns"],
        "text": seg["text"].strip(),
        "words": seg.get("words") or [],
        "chunks": seg["source"],
    }


def _line(part: list[dict[str, Any]]) -> dict[str, Any]:
    segs: list[dict[str, Any]] = []
    for x in part:
        if not segs or segs[-1] is not x["seg"]:
            segs.append(x["seg"])
    first, last = part[0], part[-1]
    words = [x["w"] for x in part]
    if len(segs) == 1 and len(words) == len(segs[0]["words"]) and not first.get("moved"):
        return _line_from_segment(segs[0])
    s0, s1 = first["seg"], last["seg"]
    start = max(s0["start_offset_ns"], min(s0["end_offset_ns"], _start(part)))
    # A line ending with its segment's last word keeps the segment's own end;
    # otherwise it ends at its (capped) last word.
    if last["i"] == len(s1["words"]) - 1:
        end = s1["end_offset_ns"]
    else:
        end = max(_capped_end(x["w"]) for x in part if x["seg"] is s1)
    end = max(start, min(s1["end_offset_ns"], end))
    return {
        "id": str(uuid.uuid5(uuid.UUID(s0["id"]), f"sentence-{first['i']}")),
        "segments": segs,
        "start_offset_ns": start,
        "end_offset_ns": end,
        "text": _text(part),
        "words": words,
        "chunks": _sub_chunks(s0, start, end) if len(segs) == 1 else None,
    }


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
        for c in chunks
        if c["start_sample"] < hi and c["start_sample"] + c["sample_count"] > lo
    ]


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

    by_track: dict[str, list[dict[str, Any]]] = {}
    for seg in raw:
        by_track.setdefault(seg["track_id"], []).append(seg)
    owner = {t["id"]: t["participant_id"] for t in manifest.get("tracks", [])}
    segments = []
    for track_id, segs in by_track.items():
        segs.sort(key=lambda x: (x["start_offset_ns"], x["end_offset_ns"]))
        track_chunks: list[dict[str, Any]] | None = None
        for line in track_lines(segs):
            first = line["segments"][0]
            chunks = line["chunks"]
            if chunks is None:
                if track_chunks is None:
                    pid = owner.get(track_id, first["participant_id"])
                    track_chunks = vault.read_chunks(pid, track_id).records
                chunks = chunk_spans(track_chunks, line["start_offset_ns"], line["end_offset_ns"])
            segments.append(_record(vault.id, run_id, line, chunks, rec_offset, utc))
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


def _record(
    session_id: str,
    run_id: str,
    line: dict[str, Any],
    chunks: list[dict[str, Any]],
    rec_offset: int,
    utc: Callable[[int], str | None],
) -> dict[str, Any]:
    segs = line["segments"]
    s = segs[0]
    # Segment-level scores of a line drawn from several segments: word-weighted mean
    # log-probability, highest no-speech probability.
    weights = [max(1, len(x.get("words") or [])) for x in segs]
    logprobs = [x.get("avg_logprob") for x in segs]
    avg_logprob = (
        sum(w * lp for w, lp in zip(weights, logprobs, strict=True)) / sum(weights)
        if all(lp is not None for lp in logprobs)
        else None
    )
    no_speech = [x["no_speech_prob"] for x in segs if x.get("no_speech_prob") is not None]
    conf = math.exp(avg_logprob) if avg_logprob is not None else None
    start, end = line["start_offset_ns"], line["end_offset_ns"]
    return {
        "schema_version": SCHEMA_VERSION,
        "id": line["id"],
        "session_id": session_id,
        "stt_run_id": run_id,
        "stt_segment_id": s["id"],
        "stt_segment_ids": [x["id"] for x in segs],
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
        "avg_logprob": avg_logprob if len(segs) > 1 else s.get("avg_logprob"),
        "no_speech_prob": max(no_speech) if no_speech else None,
        "source": {
            "track_id": s["track_id"],
            "chunks": chunks,
            "stt_raw": f"stt/{run_id}/{s['raw_ref']}",
            "stt_raw_refs": [f"stt/{run_id}/{x['raw_ref']}" for x in segs],
        },
        "words": line["words"],
        "overlaps_with": [],
    }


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
