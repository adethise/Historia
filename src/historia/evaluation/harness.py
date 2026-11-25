"""Measure transcription quality against reviewed text (design study N5, §8).

Reference text is what reviewers confirmed: lines in effect that are reviewed or
corrected, not excluded and not marked unclear. The audit sample, when it has
been reviewed, gives an unbiased subset.

``baseline_report``
    How good the review base (the original STT run) was, from the review alone.

``run_experiment``
    Re-decode each reference line's audio under a candidate configuration and
    score it. Each line is decoded with surrounding context (default 20 s, never
    more than 30 s so ``initial_prompt`` applies to the whole window) and the
    words whose midpoint falls inside the line are its hypothesis. Compare
    configurations run the *same way* (e.g. "plain" vs "hotwords"): the span
    method differs from the full-window base run.

Every experiment, including failed ones, is appended to
``<Chronicle>/evaluation/runs.jsonl``; per-line text goes to
``<Chronicle>/evaluation/<id>/lines.jsonl``. Both stay in the Chronicle (real
speech): never commit them.
"""

from __future__ import annotations

import statistics
import time
import traceback
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.core.models import SAMPLE_RATE, ns_to_samples, samples_to_ns
from historia.evaluation import metrics as M
from historia.review.effective import raw_words
from historia.review.flags import load_audit_sample
from historia.review.fold import EffectiveLine
from historia.review.glossary import Glossary
from historia.review.session import ReviewSession
from historia.storage.atomic import write_new_file
from historia.storage.journal import append_jsonl, dumps
from historia.transcription.audio import RATIO, decode_window
from historia.transcription.types import SpeechToText

EVALUATION_DIR = "evaluation"
RUNS_FILE = "runs.jsonl"
MAX_CONTEXT_S = 30.0
ACTIVE_GAP_S = 300.0


@dataclass(frozen=True)
class RefLine:
    line_id: str
    track_id: str
    participant_id: str
    start_ns: int
    end_ns: int
    reference: str
    raw: str  # what the base STT run said for this line
    confirmed_unchanged: bool  # reviewed, and the text was never changed
    in_audit: bool


def _raw_for(line: EffectiveLine) -> str:
    if line.parent_id is None:
        return line.raw_text
    return "".join(w["text"] for w in raw_words(line)).strip()


def reference_lines(review: ReviewSession) -> list[RefLine]:
    audit_ids = set(load_audit_sample(review) or [])
    out = []
    for line in review.lines(include_excluded=False):
        if line.unclear is not None or not (line.reviewed or line.corrected):
            continue
        root = line
        while root.parent_id is not None:
            root = review.state.lines[root.parent_id]
        raw = _raw_for(line)
        out.append(
            RefLine(
                line.id,
                line.track_id,
                line.participant_id,
                line.start_offset_ns,
                line.end_offset_ns,
                line.text,
                raw,
                confirmed_unchanged=line.reviewed
                and line.parent_id is None
                and "text" not in line.last_event_by_field,
                in_audit=root.id in audit_ids,
            )
        )
    return out


def _scores(pairs: list[tuple[str, str]], names: list[str]) -> dict[str, Any]:
    return {
        "lines": len(pairs),
        "wer": M.wer(pairs).as_dict(),
        "wer_folded": M.wer(pairs, accents=False).as_dict(),
        "cer": M.cer(pairs).as_dict(),
        "names": [
            s.as_dict() for s in M.name_scores(pairs, names) if s.in_reference or s.in_hypothesis
        ],
    }


def _effort(review: ReviewSession) -> dict[str, Any]:
    applied = review.state.applied
    times = sorted(datetime.fromisoformat(e["utc"].replace("Z", "+00:00")) for e in applied)
    active = sum(
        min((b - a).total_seconds(), ACTIVE_GAP_S) if (b - a).total_seconds() < ACTIVE_GAP_S else 0
        for a, b in zip(times, times[1:], strict=False)
    )
    return {
        "events": len(applied),
        "by_kind": dict(Counter(e["kind"] for e in applied)),
        "by_origin": dict(Counter((e.get("origin") or {}).get("type", "manual") for e in applied)),
        "batches": len({e["batch_id"] for e in applied if e.get("batch_id")}),
        "active_minutes_estimate": round(active / 60, 1),
    }


def baseline_report(review: ReviewSession, glossary: Glossary | None) -> dict[str, Any]:
    """Quality of the review base's STT run, measured against reviewed text."""
    refs = reference_lines(review)
    names = glossary.hotword_terms() if glossary else []
    pairs = [(r.reference, r.raw) for r in refs]
    audit = [(r.reference, r.raw) for r in refs if r.in_audit]
    lines = review.lines()
    base_by_id = {b["id"]: b for b in (review.base.lines if review.base else [])}
    deltas_start, deltas_end = [], []
    for line in lines:
        if "start_offset_ns" in line.last_event_by_field and line.id in base_by_id:
            b = base_by_id[line.id]
            deltas_start.append(abs(line.start_offset_ns - b["start_offset_ns"]) / 1e6)
            deltas_end.append(abs(line.end_offset_ns - b["end_offset_ns"]) / 1e6)

    def p95(values: list[float]) -> float | None:
        if not values:
            return None
        return round(sorted(values)[max(0, round(0.95 * len(values)) - 1)], 1)

    speaker_changed = sum(
        1 for x in lines if x.participant_id != x.base["speaker"]["participant_id"]
    )
    return {
        "kind": "baseline",
        "session_id": review.vault.id,
        "review_base_id": review.base.id if review.base else None,
        "stt_run_id": review.stt_run_id,
        "revision": review.revision,
        "glossary_revision": glossary.revision if glossary else None,
        "total_lines": len(lines),
        "reference": _scores(pairs, names),
        "audit_sample": {
            "size": len(load_audit_sample(review) or []),
            "reviewed": len(audit),
            **(_scores(audit, names) if audit else {}),
        },
        "speakers": {
            "reattributed_lines": speaker_changed,
            "excluded": dict(Counter(x.excluded for x in lines if x.excluded)),
        },
        "bounds": {
            "corrected_lines": len(deltas_start),
            "mean_start_shift_ms": round(statistics.mean(deltas_start), 1)
            if deltas_start
            else None,
            "mean_end_shift_ms": round(statistics.mean(deltas_end), 1) if deltas_end else None,
            "p95_start_shift_ms": p95(deltas_start),
            "p95_end_shift_ms": p95(deltas_end),
        },
        "effort": _effort(review),
    }


def _decode_line(review: ReviewSession, stt: SpeechToText, ref: RefLine, context_s: float) -> str:
    context_ns = int(min(context_s, MAX_CONTEXT_S) * 1e9)
    lo, hi = review.track_span_ns(ref.track_id)
    duration = ref.end_ns - ref.start_ns
    pad = max(0, (context_ns - duration) // 2)
    start, end = max(lo, ref.start_ns - pad), min(hi, ref.end_ns + pad)
    s0 = ns_to_samples(start) // RATIO * RATIO  # align to the 16 kHz grid
    audio = decode_window(
        review.vault.root, review.track_chunks(ref.track_id), s0, ns_to_samples(end)
    )
    out = stt.transcribe(audio)
    picked = []
    for seg in out.segments:
        for w in seg.words:
            mid = s0 + round((w.start_s + w.end_s) / 2 * SAMPLE_RATE)
            if ref.start_ns <= samples_to_ns(mid) < ref.end_ns:
                picked.append(w.text)
    return "".join(picked).strip()


def run_experiment(
    review: ReviewSession,
    glossary: Glossary | None,
    stt: SpeechToText,
    name: str,
    clock: Clock,
    *,
    context_s: float = 20.0,
    limit: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Re-decode every reference line under ``stt``; return the scored result."""
    refs = reference_lines(review)[: limit or None]
    names = glossary.hotword_terms() if glossary else []
    started = time.monotonic()
    result: dict[str, Any] = {
        "kind": "experiment",
        "id": new_id(),
        "name": name,
        "utc": iso_utc(clock.utc_now()),
        "session_id": review.vault.id,
        "review_base_id": review.base.id if review.base else None,
        "revision": review.revision,
        "glossary_revision": glossary.revision if glossary else None,
        "method": {"span": "line + context", "context_s": min(context_s, MAX_CONTEXT_S)},
        "status": "running",
    }
    lines_out = []
    try:
        load = getattr(stt, "load", None)
        if callable(load):
            load()
        result["stt"] = stt.describe()
        for i, ref in enumerate(refs, 1):
            hyp = _decode_line(review, stt, ref, context_s)
            lines_out.append(
                {
                    "line_id": ref.line_id,
                    "reference": ref.reference,
                    "raw": ref.raw,
                    "hypothesis": hyp,
                    "in_audit": ref.in_audit,
                    "confirmed_unchanged": ref.confirmed_unchanged,
                }
            )
            if progress:
                progress(i, len(refs))
        pairs = [(x["reference"], x["hypothesis"]) for x in lines_out]
        audit = [(x["reference"], x["hypothesis"]) for x in lines_out if x["in_audit"]]
        dmg = M.damage(
            [
                (x["line_id"], x["reference"], x["hypothesis"])
                for x in lines_out
                if x["confirmed_unchanged"]
            ]
        )
        result.update(
            status="completed",
            reference=_scores(pairs, names),
            audit_sample=_scores(audit, names) if audit else None,
            damage={
                "confirmed_lines": dmg.confirmed_lines,
                "changed": dmg.changed,
                "rate": None if dmg.rate is None else round(dmg.rate, 4),
            },
            stock_hallucinations=sum(M.stock_hallucination(x["hypothesis"]) for x in lines_out),
            empty_hypotheses=sum(1 for x in lines_out if not x["hypothesis"]),
        )
    except Exception as e:  # noqa: BLE001 - a failed experiment is recorded, not lost
        result.update(
            status="failed",
            error=f"{type(e).__name__}: {e}",
            traceback=traceback.format_exc(limit=5),
        )
        try:
            result["stt"] = stt.describe()
        except Exception:  # noqa: BLE001
            result.setdefault("stt", None)
    result["duration_s"] = round(time.monotonic() - started, 1)
    result["lines_scored"] = len(lines_out)
    result["_lines"] = lines_out
    return result


def record(chronicle_root: Path, result: dict[str, Any]) -> Path:
    """Append the result (without per-line text) to the Chronicle's experiment
    journal; per-line text goes to its own file. Returns the journal path."""
    folder = chronicle_root / EVALUATION_DIR
    folder.mkdir(exist_ok=True)
    lines = result.pop("_lines", None)
    result.setdefault("id", new_id())
    if lines:
        d = folder / result["id"]
        d.mkdir(exist_ok=True)
        write_new_file(d / "lines.jsonl", "".join(dumps(x) + "\n" for x in lines).encode("utf-8"))
        result["lines_file"] = f"{result['id']}/lines.jsonl"
    path = folder / RUNS_FILE
    append_jsonl(path, result)
    return path


def summary_lines(result: dict[str, Any]) -> list[str]:
    """Human-readable lines for the CLI."""
    out = [f"{result['kind']}: {result.get('name', '')} status={result.get('status', 'ok')}"]
    for label in ("reference", "audit_sample"):
        block = result.get(label) or {}
        if not block or not block.get("lines"):
            continue
        w, c = block["wer"]["rate"], block["cer"]["rate"]
        out.append(f"  {label}: {block['lines']} lines, WER {w}, CER {c}")
        for n in block.get("names", []):
            out.append(
                f"    name {n['name']}: precision {n['precision']} recall {n['recall']} "
                f"(ref {n['in_reference']}, hyp {n['in_hypothesis']})"
            )
    if result.get("damage"):
        d = result["damage"]
        out.append(f"  damage: {d['changed']}/{d['confirmed_lines']} confirmed lines changed")
    if "stock_hallucinations" in result:
        out.append(f"  stock hallucinations: {result['stock_hallucinations']}")
    if result.get("error"):
        out.append(f"  error: {result['error']}")
    return out


__all__ = [
    "RefLine",
    "baseline_report",
    "record",
    "reference_lines",
    "run_experiment",
    "summary_lines",
]
