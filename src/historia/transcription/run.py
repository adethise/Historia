"""Post-capture transcription runs.

A run transcribes every track of a captured (or interrupted) session, one
participant track at a time, so attribution is inherited, never diarized.

Layout::

    stt/<run_id>/run.json          provider, settings, inputs (chunk ids + checksums), status
    stt/<run_id>/raw/<track>-wNNN.json   provider response per window, written first
    stt/<run_id>/segments.jsonl    normalized segments on the session timeline

Rules:

- The session lock is held for the whole run, so a run never overlaps recording,
  recovery, or another run.
- Input chunks are verified against their checksums before any STT; evidence
  that changed is never transcribed.
- Each attempt is a new run ID; earlier runs are never modified except to mark a
  run left ``running`` by a killed worker as ``abandoned``.
- Long tracks are processed in windows (default 10 min). A window is extended by an
  overlap (default 30 s); only segments starting before the window's nominal end
  are kept, and the next window starts where the last kept segment ended. A
  segment that runs into the decoded edge is not kept; the next window restarts at
  its beginning. No duplicates, no words cut at a window edge.
- Windows whose chunks are known to be pure silence are skipped (no hallucinated
  text on silent tracks).
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.core.models import SAMPLE_RATE, samples_to_ns
from historia.core.state import SessionState, check_transition
from historia.storage.atomic import replace_file, write_new_file
from historia.storage.chronicle import Chronicle
from historia.storage.journal import append_jsonl, dumps
from historia.storage.lock import SessionLock
from historia.storage.vault import SessionVault
from historia.transcription.audio import decode_window, has_speech, overlapping
from historia.transcription.export import export_transcript
from historia.transcription.types import SpeechToText, SttOutput

log = logging.getLogger(__name__)

SEGMENT_NAMESPACE = uuid.UUID("6f1d1d2c-7c1e-4f4e-9d38-1f3f0d6a1b7e")
TRANSCRIBABLE = {"captured", "interrupted", "transcribed", "transcription_failed", "transcribing"}
#: Whisper's own hallucination heuristic: likely silence, low confidence.
NO_SPEECH_PROB = 0.6
LOW_LOGPROB = -1.0
#: A segment ending this close to the decoded edge may have been cut by it.
EDGE_SAMPLES = SAMPLE_RATE // 10


@dataclass(frozen=True)
class RunProgress:
    """A snapshot for progress displays. ``fraction`` never goes backwards."""

    stage: str  # "checking audio", "loading model", "transcribing", "exporting", "done"
    fraction: float
    track_index: int = 0  # 1-based; 0 before the first track
    track_count: int = 0
    audio_done_s: float = 0.0
    audio_total_s: float = 0.0
    elapsed_s: float = 0.0
    eta_s: float | None = None
    speed_x: float | None = None  # audio seconds processed per wall-clock second


Progress = Callable[[RunProgress], None]


class _Tracker:
    def __init__(self, total_samples: int, track_count: int, callback: Progress | None):
        self.total = max(1, total_samples)
        self.track_count = track_count
        self.callback = callback
        self.started = time.monotonic()
        self.done = 0
        self.track_index = 0
        self.stage = "starting"

    def report(self, stage: str | None = None, done: int | None = None) -> None:
        if stage is not None:
            self.stage = stage
        if done is not None:
            self.done = max(self.done, min(done, self.total))
        if self.callback is None:
            return
        elapsed = time.monotonic() - self.started
        fraction = self.done / self.total
        audio_done = self.done / SAMPLE_RATE
        eta = speed = None
        if fraction >= 0.02 and elapsed > 1:
            eta = elapsed * (1 - fraction) / fraction
            speed = audio_done / elapsed
        self.callback(
            RunProgress(
                self.stage,
                fraction,
                self.track_index,
                self.track_count,
                audio_done,
                self.total / SAMPLE_RATE,
                elapsed,
                eta,
                speed,
            )
        )


class TranscriptionError(Exception):
    pass


@dataclass
class RunReport:
    run_id: str
    status: str
    segments: int = 0
    windows: int = 0
    skipped_silent_windows: int = 0
    filtered_segments: int = 0
    abandoned_runs: list[str] = field(default_factory=list)
    error: str | None = None
    transcript_dir: str | None = None
    export_error: str | None = None
    # Wall-clock timing of the run (model load included), and the track audio it covered.
    duration_s: float = 0.0
    model_load_s: float = 0.0
    audio_s: float = 0.0

    @property
    def speed_x(self) -> float | None:
        """Track audio seconds per wall-clock second over the whole run."""
        return self.audio_s / self.duration_s if self.duration_s > 0 and self.audio_s else None


def format_duration(seconds: float) -> str:
    s = int(round(max(0.0, seconds)))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _write_json(path: Any, obj: dict[str, Any], *, new: bool = False) -> None:
    data = (dumps(obj) + "\n").encode("utf-8")
    (write_new_file if new else replace_file)(path, data)


def transcribe_session(
    chronicle: Chronicle,
    session_id: str,
    stt: SpeechToText,
    clock: Clock,
    *,
    window_s: int = 600,
    overlap_s: int = 30,
    lock_timeout: float = 3.0,
    progress: Progress | None = None,
    purpose: str = "transcript",
) -> RunReport:
    """``purpose="comparison"`` (Phase 2, ADR 0010): an extra run, e.g. with glossary
    hotwords, kept beside the session's transcript run. It never becomes the
    current run and never re-exports the transcript; review shows where it
    disagrees as alternative readings."""
    if purpose not in ("transcript", "comparison"):
        raise ValueError(f"unknown run purpose {purpose!r}")
    vault = SessionVault(chronicle.sessions_dir / session_id)
    lock = SessionLock(vault.root)
    if not lock.try_acquire(timeout=lock_timeout):
        raise TranscriptionError("session is in use (recording, recovery, or another run)")
    try:
        return _run(vault, stt, clock, window_s, overlap_s, progress, chronicle.name, purpose)
    finally:
        lock.release()


def _run(
    vault: SessionVault,
    stt: SpeechToText,
    clock: Clock,
    window_s: int,
    overlap_s: int,
    progress: Progress | None,
    chronicle_name: str = "",
    purpose: str = "transcript",
) -> RunReport:
    def now() -> str:
        return iso_utc(clock.utc_now())

    def audit(event: str, **fields: Any) -> None:
        vault.audit(
            {
                "event": event,
                "utc": now(),
                "offset_ns": None,
                "session_id": vault.id,
                "by": "transcription",
                **fields,
            }
        )

    manifest = vault.read_manifest()
    state = manifest.get("state")
    if purpose == "comparison" and not manifest.get("current_stt_run"):
        raise TranscriptionError("a comparison run needs a completed transcript run first")
    if state not in TRANSCRIBABLE:
        raise TranscriptionError(
            f"session is {state}; only captured or interrupted sessions can be transcribed"
            + (" (run recovery first)" if state in ("recording", "finalizing") else "")
        )
    run_id = new_id()
    report = RunReport(run_id=run_id, status="running")
    runs: list[dict[str, Any]] = manifest.setdefault("stt_runs", [])

    def set_state(target: SessionState, **fields: Any) -> None:
        current = SessionState(manifest["state"])
        check_transition(current, target)
        manifest["state"] = target.value
        audit("state_changed", **{"from": current.value, "to": target.value}, **fields)
        vault.write_manifest(manifest)

    # A worker killed mid-run left "transcribing" + a "running" run behind.
    if state == "transcribing":
        for r in runs:
            if r.get("status") == "running":
                r["status"] = "abandoned"
                report.abandoned_runs.append(r["id"])
                run_json = vault.root / "stt" / r["id"] / "run.json"
                if run_json.exists():
                    meta = json.loads(run_json.read_text(encoding="utf-8"))
                    meta.update(status="abandoned", ended_utc=None, abandoned_utc=now())
                    _write_json(run_json, meta)
        set_state(SessionState.TRANSCRIPTION_FAILED, reason="previous run abandoned")

    participants = {p["id"]: p for p in manifest.get("participants", [])}
    tracks = sorted(manifest.get("tracks", []), key=lambda t: t.get("start_sample") or 0)
    for t in tracks:
        t["chunks"] = vault.read_chunks(t["participant_id"], t["id"]).records

    run_dir = vault.root / "stt" / run_id
    (run_dir / "raw").mkdir(parents=True)
    run_meta: dict[str, Any] = {
        "id": run_id,
        "session_id": vault.id,
        "status": "running",
        "purpose": purpose,
        "started_utc": now(),
        "ended_utc": None,
        "stt": stt.describe(),
        "settings": {
            "window_s": window_s,
            "overlap_s": overlap_s,
            "no_speech_prob": NO_SPEECH_PROB,
            "low_logprob": LOW_LOGPROB,
        },
        "inputs": [
            {
                "track_id": t["id"],
                "participant_id": t["participant_id"],
                "chunks": [
                    {"id": c["id"], "path": c["path"], "sha256": c["sha256"]} for c in t["chunks"]
                ],
            }
            for t in tracks
        ],
    }
    _write_json(run_dir / "run.json", run_meta, new=True)
    runs.append(
        {
            "id": run_id,
            "status": "running",
            "purpose": purpose,
            "started_utc": run_meta["started_utc"],
            "provider": run_meta["stt"].get("provider"),
            "model": run_meta["stt"].get("model"),
        }
    )
    set_state(SessionState.TRANSCRIBING, run_id=run_id)

    spans = [_track_span(t) for t in tracks]
    tracker = _Tracker(sum(e - s for s, e in spans), len(tracks), progress)
    report.audio_s = sum(e - s for s, e in spans) / SAMPLE_RATE
    started = time.monotonic()

    def timing() -> dict[str, Any]:
        report.duration_s = time.monotonic() - started
        speed = report.speed_x
        return {
            "duration_s": round(report.duration_s, 1),
            "model_load_s": round(report.model_load_s, 1),
            "audio_s": round(report.audio_s, 1),
            "speed_x": round(speed, 2) if speed else None,
        }

    try:
        tracker.report("checking audio")
        for t in tracks:
            for c in t["chunks"]:
                if not vault.verify_chunk(c):
                    raise TranscriptionError(f"checksum mismatch: {c['path']}")
        load = getattr(stt, "load", None)
        if callable(load) and any(e > s for s, e in spans):
            tracker.report("loading model")
            load_started = time.monotonic()
            load()
            report.model_load_s = time.monotonic() - load_started
            run_meta["stt"] = stt.describe()  # the device actually in use after loading
            _write_json(run_dir / "run.json", run_meta)
        done_before = 0
        for i, (t, (s, e)) in enumerate(zip(tracks, spans, strict=True), 1):
            tracker.track_index = i
            tracker.report("transcribing", done_before)
            _transcribe_track(
                vault,
                stt,
                t,
                participants.get(t["participant_id"], {}),
                run_id,
                run_dir,
                window_s,
                overlap_s,
                report,
                lambda pos, base=done_before, start=s: tracker.report(done=base + pos - start),
            )
            done_before += e - s
            tracker.report(done=done_before)
    except BaseException as e:
        report.status = "failed"
        report.error = f"{type(e).__name__}: {e}"
        if isinstance(e, KeyboardInterrupt):
            report.error = "interrupted by user"
        run_meta.update(
            status="failed",
            ended_utc=now(),
            error=report.error,
            stt=stt.describe(),
            timing=timing(),
        )
        _write_json(run_dir / "run.json", run_meta)
        runs[-1].update(status="failed", error=report.error, duration_s=round(report.duration_s, 1))
        if purpose == "comparison":
            # The session's own transcript is still fine: only the extra run failed.
            set_state(SessionState.TRANSCRIBED, run_id=run_id, error=report.error, purpose=purpose)
        else:
            set_state(SessionState.TRANSCRIPTION_FAILED, run_id=run_id, error=report.error)
        if isinstance(e, KeyboardInterrupt):
            raise
        log.error(
            "transcription run %s failed after %s: %s",
            run_id,
            format_duration(report.duration_s),
            type(e).__name__,
        )
        return report

    report.status = "completed"
    run_meta.update(
        status="completed",
        ended_utc=now(),
        stt=stt.describe(),  # final state, including any mid-run CPU fallback
        counts={
            "segments": report.segments,
            "windows": report.windows,
            "skipped_silent_windows": report.skipped_silent_windows,
            "filtered_segments": report.filtered_segments,
        },
        timing=timing(),
    )
    _write_json(run_dir / "run.json", run_meta)
    runs[-1].update(
        status="completed",
        ended_utc=run_meta["ended_utc"],
        segments=report.segments,
        duration_s=round(report.duration_s, 1),
    )
    log.info(
        "transcription run %s completed in %s (model load %s; %.0f s of track audio, %s)",
        run_id,
        format_duration(report.duration_s),
        format_duration(report.model_load_s),
        report.audio_s,
        f"{report.speed_x:.1f}x real time" if report.speed_x else "no audio",
    )
    if purpose == "comparison":
        set_state(SessionState.TRANSCRIBED, run_id=run_id, purpose=purpose)
        tracker.report("done", tracker.total)
        return report
    manifest["current_stt_run"] = run_id
    set_state(SessionState.TRANSCRIBED, run_id=run_id)
    tracker.report("exporting")
    try:
        report.transcript_dir = str(
            export_transcript(vault, clock, run_id=run_id, chronicle_name=chronicle_name)
        )
    except Exception as e:  # noqa: BLE001 - the run itself succeeded; export is rebuildable
        report.export_error = f"{type(e).__name__}: {e}"
        audit("transcript_export_failed", run_id=run_id, error=report.export_error)
    tracker.report("done", tracker.total)
    return report


def _track_span(track: dict[str, Any]) -> tuple[int, int]:
    chunks = track["chunks"]
    if not chunks:
        return 0, 0
    return chunks[0]["start_sample"], chunks[-1]["start_sample"] + chunks[-1]["sample_count"]


def _transcribe_track(
    vault: SessionVault,
    stt: SpeechToText,
    track: dict[str, Any],
    participant: dict[str, Any],
    run_id: str,
    run_dir: Any,
    window_s: int,
    overlap_s: int,
    report: RunReport,
    at: Callable[[int], None] | None = None,
) -> None:
    """``at(sample)`` is called with the track position reached so far."""
    chunks = track["chunks"]
    if not chunks:
        return
    start, end = _track_span(track)
    window, overlap = window_s * SAMPLE_RATE, overlap_s * SAMPLE_RATE
    cursor, k = start, 0
    while cursor < end:
        nominal_end = min(end, cursor + window)
        decode_end = min(end, nominal_end + overlap)
        in_window = overlapping(chunks, cursor, decode_end)
        if not has_speech(in_window):
            report.skipped_silent_windows += 1
            cursor, k = nominal_end, k + 1
            if at:
                at(cursor)
            continue
        audio = decode_window(vault.root, chunks, cursor, decode_end)
        span_end = decode_end if decode_end >= end else nominal_end

        def window_progress(
            fraction: float, base: int = cursor, span: int = span_end - cursor
        ) -> None:
            if at:
                at(base + int(span * max(0.0, min(1.0, fraction))))

        output = stt.transcribe(audio, progress=window_progress)
        report.windows += 1
        raw_name = f"{track['id']}-w{k:03d}.json"
        _write_json(
            run_dir / "raw" / raw_name,
            {
                "run_id": run_id,
                "track_id": track["id"],
                "window": k,
                "start_sample": cursor,
                "end_sample": decode_end,
                "language": output.language,
                "language_probability": output.language_probability,
                "response": output.raw,
            },
            new=True,
        )
        last_end = None
        deferred: int | None = None
        for i, seg in enumerate(output.segments):
            s = cursor + round(seg.start_s * SAMPLE_RATE)
            e = min(end, cursor + round(seg.end_s * SAMPLE_RATE))
            if decode_end < end:
                if s >= nominal_end:
                    continue  # belongs to the next window
                if e >= decode_end - EDGE_SAMPLES and s > cursor:
                    # Runs into the decoded edge, so it may be cut: redo it from its
                    # own start in the next window (later segments are redone too).
                    deferred = s
                    break
            last_end = max(last_end or e, e)
            if _filtered(seg) or not seg.text.strip():
                report.filtered_segments += 1
                continue
            append_jsonl(
                run_dir / "segments.jsonl",
                _normalize(
                    seg, s, e, cursor, chunks, track, participant, run_id, k, i, output, raw_name
                ),
            )
            report.segments += 1
        if deferred is not None:
            cursor = deferred
        elif decode_end < end:
            cursor = max(nominal_end, last_end or nominal_end)
        else:
            cursor = end
        if at:
            at(cursor)
        k += 1


def _filtered(seg: Any) -> bool:
    return (
        seg.no_speech_prob is not None
        and seg.no_speech_prob > NO_SPEECH_PROB
        and seg.avg_logprob is not None
        and seg.avg_logprob < LOW_LOGPROB
    )


def _normalize(
    seg: Any,
    s: int,
    e: int,
    window_start: int,
    chunks: list[dict[str, Any]],
    track: dict[str, Any],
    participant: dict[str, Any],
    run_id: str,
    k: int,
    i: int,
    output: SttOutput,
    raw_name: str,
) -> dict[str, Any]:
    sources = [
        {
            "chunk_id": c["id"],
            "path": c["path"],
            "start_sample_in_chunk": max(s, c["start_sample"]) - c["start_sample"],
            "end_sample_in_chunk": min(e, c["start_sample"] + c["sample_count"])
            - c["start_sample"],
        }
        for c in overlapping(chunks, s, max(e, s + 1))
    ]
    words = [
        {
            "text": w.text,
            "probability": w.probability,
            "start_offset_ns": samples_to_ns(window_start + round(w.start_s * SAMPLE_RATE)),
            "end_offset_ns": samples_to_ns(window_start + round(w.end_s * SAMPLE_RATE)),
        }
        for w in seg.words
    ]
    return {
        "id": str(uuid.uuid5(SEGMENT_NAMESPACE, f"{run_id}:{track['id']}:{k}:{i}")),
        "stt_run_id": run_id,
        "participant_id": track["participant_id"],
        "discord_user_id": participant.get("discord_user_id"),
        "display_name": participant.get("display_name"),
        "track_id": track["id"],
        "start_sample": s,
        "end_sample": e,
        "start_offset_ns": samples_to_ns(s),
        "end_offset_ns": samples_to_ns(e),
        "text": seg.text.strip(),
        "language": output.language,
        "avg_logprob": seg.avg_logprob,
        "no_speech_prob": seg.no_speech_prob,
        "words": words,
        "source": sources,
        "raw_ref": f"raw/{raw_name}#response.segments[{i}]",
    }
