"""Evidence report for one session: the checks behind the Phase 1 exit gates.

Read-only. Decodes every chunk (Opus decodes far faster than real time, but a long
session still takes minutes) and reports, per participant: consent, intervals,
tracks, playable chunks, checksums, speech onsets, and pairwise overlapping speech.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

import av
import numpy as np

from historia.core.models import SAMPLE_RATE
from historia.storage.vault import SessionVault

WINDOW = SAMPLE_RATE // 50  # 20 ms
SPEECH_RMS = 0.02
MIN_BURST = 0.05  # seconds; short enough to keep a hand clap


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class ParticipantReport:
    participant_id: str
    display_name: str
    consent: str
    ever_consented: bool
    intervals: int
    tracks: int
    chunks: int
    audio_seconds: float
    speech_seconds: float
    onsets_s: list[float] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass
class VerifyReport:
    session_id: str
    title: str
    state: str
    stop_reason: str | None
    checks: list[Check] = field(default_factory=list)
    participants: list[ParticipantReport] = field(default_factory=list)
    overlaps_s: dict[str, float] = field(default_factory=dict)
    stt_runs: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def to_json(self) -> str:
        return json.dumps(asdict(self) | {"ok": self.ok}, indent=2)


def _decode(path: Any) -> np.ndarray:
    parts = []
    with av.open(str(path)) as c:
        for frame in c.decode(audio=0):
            a = frame.to_ndarray()
            parts.append(a.mean(axis=0) if frame.format.is_planar else a.reshape(-1, 2).mean(1))
    return np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, np.float32)


def _speech_regions(audio: np.ndarray, start_sample: int) -> list[tuple[int, int]]:
    n = len(audio) // WINDOW
    if n == 0:
        return []
    loud = np.sqrt((audio[: n * WINDOW].reshape(n, WINDOW) ** 2).mean(1)) > SPEECH_RMS
    regions, begin = [], None
    for i, v in enumerate(list(loud) + [False]):
        if v and begin is None:
            begin = i
        elif not v and begin is not None:
            regions.append((start_sample + begin * WINDOW, start_sample + i * WINDOW))
            begin = None
    return regions


def _merge(regions: list[tuple[int, int]], gap: int = SAMPLE_RATE // 4) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for s, e in sorted(regions):
        if out and s - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out if e - s >= MIN_BURST * SAMPLE_RATE]


def _overlap(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> int:
    total, i, j = 0, 0, 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        total += max(0, hi - lo)
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def verify_session(vault: SessionVault, *, max_onsets: int = 40) -> VerifyReport:
    m = vault.read_manifest()
    report = VerifyReport(vault.id, m.get("title", ""), m.get("state", "?"), m.get("stop_reason"))
    rec0 = m.get("recording_started_offset_ns") or 0
    terminal = {"captured", "interrupted", "transcribing", "transcribed", "transcription_failed"}
    report.checks.append(
        Check(
            "explicit terminal capture state",
            report.state in terminal,
            f"state={report.state}, stop_reason={report.stop_reason}",
        )
    )

    tracks_by_pid: dict[str, list[dict[str, Any]]] = {}
    for t in m.get("tracks", []):
        tracks_by_pid.setdefault(t["participant_id"], []).append(t)
    all_paths: list[str] = []
    bad_sums, unplayable, missing_end = [], [], []
    regions_by_name: dict[str, list[tuple[int, int]]] = {}

    for p in m.get("participants", []):
        history = [h["state"] for h in p.get("consent_history", [])]
        ever = "consented" in history
        tracks = tracks_by_pid.get(p["id"], [])
        pr = ParticipantReport(
            p["id"],
            p.get("display_name", ""),
            p.get("consent", "?"),
            ever,
            len(p.get("intervals", [])),
            len(tracks),
            0,
            0.0,
            0.0,
        )
        regions: list[tuple[int, int]] = []
        for t in tracks:
            if t.get("end_sample") is None:
                missing_end.append(t["id"])
            chunks = vault.read_chunks(p["id"], t["id"]).records
            pr.chunks += len(chunks)
            for c in chunks:
                all_paths.append(c["path"])
                if not vault.verify_chunk(c):
                    bad_sums.append(c["path"])
                    continue
                audio = _decode(vault.root / c["path"])
                if len(audio) != c["sample_count"]:
                    unplayable.append(c["path"])
                pr.audio_seconds += len(audio) / SAMPLE_RATE
                regions += _speech_regions(audio, c["start_sample"])
        merged = _merge(regions)
        pr.speech_seconds = round(sum(e - s for s, e in merged) / SAMPLE_RATE, 2)
        pr.audio_seconds = round(pr.audio_seconds, 2)
        pr.onsets_s = [
            round((s * 1_000_000_000 // SAMPLE_RATE - rec0) / 1e9, 3)
            for s, _ in merged[:max_onsets]
        ]
        if not ever and (vault.root / "audio" / p["id"]).exists():
            pr.problems.append("audio stored without consent")
        if ever and not tracks:
            pr.problems.append("consented but no track")
        regions_by_name[pr.display_name] = merged
        report.participants.append(pr)

    report.checks += [
        Check("every chunk matches its checksum", not bad_sums, ", ".join(bad_sums[:5])),
        Check(
            "every chunk is playable at its recorded length",
            not unplayable,
            ", ".join(unplayable[:5]),
        ),
        Check("no chunk file shared or overwritten", len(all_paths) == len(set(all_paths))),
        Check("every track closed with an end time", not missing_end, ", ".join(missing_end)),
        Check(
            "no audio for anyone who never consented",
            not any("without consent" in x for p in report.participants for x in p.problems),
        ),
        Check(
            "each consenting participant has their own track(s)",
            all(p.tracks > 0 for p in report.participants if p.ever_consented),
        ),
    ]
    names = list(regions_by_name)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            ov = _overlap(regions_by_name[a], regions_by_name[b]) / SAMPLE_RATE
            if ov > 0:
                report.overlaps_s[f"{a} + {b}"] = round(ov, 2)
    report.stt_runs = [
        {k: r.get(k) for k in ("id", "status", "model", "segments")} for r in m.get("stt_runs", [])
    ]
    return report


def render(report: VerifyReport) -> str:
    lines = [
        f"Session: {report.title}  ({report.session_id})",
        f"State: {report.state}   stop reason: {report.stop_reason}",
        "",
        "Checks:",
    ]
    lines += [
        f"  [{'PASS' if c.ok else 'FAIL'}] {c.name}" + (f" — {c.detail}" if c.detail else "")
        for c in report.checks
    ]
    lines += ["", "Participants:"]
    for p in report.participants:
        lines.append(
            f"  {p.display_name}: consent {p.consent}; {p.intervals} interval(s), "
            f"{p.tracks} track(s), {p.chunks} chunk(s), {p.audio_seconds:.1f} s audio, "
            f"{p.speech_seconds:.1f} s speech"
        )
        if p.onsets_s:
            lines.append(
                "      speech starts at (s since recording start): "
                + ", ".join(f"{x:.2f}" for x in p.onsets_s)
            )
        for problem in p.problems:
            lines.append(f"      PROBLEM: {problem}")
    lines += ["", "Overlapping speech (seconds):"]
    lines += [f"  {k}: {v:.2f}" for k, v in report.overlaps_s.items()] or ["  none detected"]
    lines += ["", "Transcription runs:"]
    lines += [
        f"  {r['id'][:8]} {r['status']} {r.get('model') or ''} "
        f"{r.get('segments') if r.get('segments') is not None else ''}".rstrip()
        for r in report.stt_runs
    ] or ["  none"]
    lines += ["", "RESULT: " + ("PASS" if report.ok else "FAIL")]
    return "\n".join(lines)
