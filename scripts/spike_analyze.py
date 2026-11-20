"""Capture spike helper (Phase 1, increment 2). Not production code.

    uv run python scripts/spike_analyze.py tones <dir>     # write the test tones
    uv run python scripts/spike_analyze.py analyze <dir>   # analyse a spike run

``analyze`` replays the received packets through Historia's own timeline and Ogg Opus
chunker, decodes the chunks, and compares where each burst landed with when the
emitter bot started playing (same machine, same QPC clock).
"""

from __future__ import annotations

import base64
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import av
import numpy as np

from historia.capture.ogg import OggOpusStream
from historia.capture.track_recorder import ClosedChunk, TrackRecorder
from historia.core.models import SAMPLE_RATE, ns_to_samples
from historia.storage.atomic import PartialChunk

FRAME = 960
TONES = {
    "a_440_3s.ogg": (440.0, 3.0),
    "b_660_3s.ogg": (660.0, 3.0),
    "a_550_2s.ogg": (550.0, 2.0),
    "a_550_05s.ogg": (550.0, 0.6),
}


# -- tones ---------------------------------------------------------------------------


def encode_tone(seconds: float, freq: float) -> list[bytes]:
    ctx = av.CodecContext.create("libopus", "w")
    ctx.sample_rate, ctx.layout, ctx.format, ctx.bit_rate = SAMPLE_RATE, "stereo", "s16", 64_000
    n = int(seconds * SAMPLE_RATE) // FRAME * FRAME
    t = np.arange(n) / SAMPLE_RATE
    mono = (0.4 * np.sin(2 * np.pi * freq * t) * 32767).astype(np.int16)
    inter = np.repeat(mono, 2)
    out: list[bytes] = []
    for i in range(0, n, FRAME):
        frame = av.AudioFrame.from_ndarray(
            inter[2 * i : 2 * (i + FRAME)].reshape(1, -1), format="s16", layout="stereo"
        )
        frame.sample_rate, frame.pts = SAMPLE_RATE, i
        out.extend(bytes(p) for p in ctx.encode(frame))
    out.extend(bytes(p) for p in ctx.encode(None))
    return out[: n // FRAME]


def write_tones(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, (freq, secs) in TONES.items():
        stream = OggOpusStream(serial=hash(name) & 0xFFFFFFFF)
        data = stream.headers()
        for p in encode_tone(secs, freq):
            stream.add(p, FRAME)
        data += stream.take_pages(eos=True)
        (directory / name).write_bytes(data)
        print(f"wrote {directory / name}")


# -- analysis ----------------------------------------------------------------------------


class Sink:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.dir = directory
        self.closed: list[ClosedChunk] = []

    def open_chunk(self, seq: int) -> PartialChunk:
        return PartialChunk(self.dir / f"{seq:06d}.ogg")

    def chunk_committed(self, chunk: ClosedChunk) -> None:
        self.closed.append(chunk)


def decode(path: Path) -> np.ndarray:
    parts = []
    with av.open(str(path)) as c:
        for f in c.decode(c.streams.audio[0]):
            a = f.to_ndarray()
            parts.append(a.mean(axis=0) if f.format.is_planar else a.reshape(-1, 2).mean(1))
    return np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, np.float32)


def onsets(sig: np.ndarray, thr: float = 0.05, win: int = 480) -> list[tuple[int, int]]:
    n = len(sig) // win
    loud = np.sqrt((sig[: n * win].reshape(n, win) ** 2).mean(1)) > thr
    regions, start = [], None
    for i, v in enumerate(loud):
        if v and start is None:
            start = i
        if not v and start is not None:
            regions.append((start * win, i * win))
            start = None
    if start is not None:
        regions.append((start * win, n * win))
    return [r for r in regions if r[1] - r[0] >= 0.25 * SAMPLE_RATE]


def pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    return s[min(len(s) - 1, int(q * (len(s) - 1)))]


def analyze(directory: Path) -> int:
    text = (directory / "events.jsonl").read_text(encoding="utf-8-sig")
    events = [json.loads(line) for line in text.splitlines() if line.strip()]
    by_type: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        by_type[e["type"]].append(e)
    ids = by_type["ids"][0]
    who_of = {ids["A"]: "A", ids["B"]: "B"}
    ready = by_type["recorder_ready"][0]["t"]
    end = by_type["end"][0]["t"] if by_type["end"] else events[-1].get("t", ready)
    summary: dict = {"recorder_ready_s": ready / 1e9, "users": {}}

    packets: dict[str, list[dict]] = defaultdict(list)
    for p in by_type["opus"]:
        packets[who_of.get(p["user"], p["user"])].append(p)

    print(f"Spike run: {directory}")
    print(
        f"recorder ready at {ready / 1e9:.3f} s; run length {(end - ready) / 1e9:.1f} s after ready"
    )
    print(f"unmapped-SSRC packets: {len(by_type['unmapped'])}")
    print(f"DAVE debug lines: {len(by_type['dave_debug'])}")
    fails = Counter(
        (who_of.get(f["user"], f["user"]), f["reason"]) for f in by_type["decrypt_failed"]
    )
    print(f"decrypt failures: {dict(fails) or 'none'}")

    ok = True
    for who in ("A", "B"):
        plist = packets.get(who, [])
        info: dict = {"packets": len(plist)}
        print(f"\n== Emitter {who}: {len(plist)} packets")
        if not plist:
            print("   NO AUDIO RECEIVED")
            ok = False
            summary["users"][who] = info
            continue
        ssrcs = list(dict.fromkeys(p["ssrc"] for p in plist))
        info["ssrcs"] = ssrcs
        print(f"   SSRCs in order: {ssrcs}")

        # Loss, reordering, jitter, RTP behaviour across silence (per SSRC).
        lost = dup = reorder = 0
        jitter_ms: list[float] = []
        gaps: list[tuple[float, float]] = []
        prev: dict[int, dict] = {}
        for p in plist:
            q = prev.get(p["ssrc"])
            if q is not None:
                d_seq = (p["seq"] - q["seq"]) & 0xFFFF
                if d_seq == 0:
                    dup += 1
                elif d_seq >= 0x8000:
                    reorder += 1
                else:
                    lost += d_seq - 1
                    d_rtp_ms = ((p["rtp"] - q["rtp"]) & 0xFFFFFFFF) / 48.0
                    d_arr_ms = (p["t"] - q["t"]) / 1e6
                    if d_arr_ms > 200:
                        gaps.append((round(d_arr_ms, 1), round(d_rtp_ms, 1)))
                    elif d_seq == 1:
                        jitter_ms.append(d_arr_ms - d_rtp_ms)
            prev[p["ssrc"]] = p
        info.update(lost=lost, duplicates=dup, reordered=reorder, silence_gaps=gaps)
        abs_j = [abs(j) for j in jitter_ms]
        info["jitter_ms"] = {"p50": pct(abs_j, 0.5), "p95": pct(abs_j, 0.95), "max": max(abs_j)}
        print(f"   lost {lost}, duplicates {dup}, reordered {reorder}")
        j = info["jitter_ms"]
        print(
            "   inter-arrival jitter |arrival - rtp| ms: "
            f"p50 {j['p50']:.2f} p95 {j['p95']:.2f} max {j['max']:.2f}"
        )
        print(f"   gaps >200 ms (arrival ms, rtp ms): {gaps}")

        # Replay through Historia's timeline + chunker, then decode.
        sink = Sink(directory / "historia" / who)
        for f in sink.dir.glob("*"):
            f.unlink()
        rec = TrackRecorder(sink, start_sample=0, chunk_samples=10 * SAMPLE_RATE)
        for p in plist:
            rec.push(
                p["ssrc"],
                p["seq"],
                p["rtp"],
                ns_to_samples(p["t"] - ready),
                base64.b64decode(p["data"]),
            )
        rec.advance_to(ns_to_samples(end - ready))
        rec.close()
        info["timeline_stats"] = dict(rec.timeline.stats)
        print(f"   timeline stats: {dict(rec.timeline.stats)}")
        sig = np.zeros(ns_to_samples(end - ready) + SAMPLE_RATE, np.float32)
        for c in sink.closed:
            audio = decode(sink.dir / f"{c.seq:06d}.ogg")
            if len(audio) != c.sample_count:
                print(f"   chunk {c.seq}: decoded {len(audio)} != recorded {c.sample_count}")
                ok = False
            sig[c.start_sample : c.start_sample + len(audio)] = audio[: len(sig) - c.start_sample]
        regions = onsets(sig)
        plays = [e for e in by_type["emitter_playing"] if e["who"] == who]
        info["bursts"] = []
        print(f"   bursts found {len(regions)}, emitter plays {len(plays)}")
        for i, play in enumerate(plays):
            expected = ns_to_samples(play["t"] - ready)
            if i < len(regions):
                s, e = regions[i]
                lat = (s - expected) / 48.0
                dur = (e - s) / SAMPLE_RATE
                info["bursts"].append({"latency_ms": round(lat, 1), "duration_s": round(dur, 2)})
                print(f"   burst {i + 1}: lands {lat:+.1f} ms after play start, lasts {dur:.2f} s")
            else:
                print(f"   burst {i + 1}: MISSING")
                ok = False
        if len(regions) != len(plays):
            ok = False
        summary["users"][who] = info
        summary["users"][who]["_signal"] = sig  # removed before writing

    # Overlap: A's first burst and B's first burst both loud in the shared window.
    a_play = [e for e in by_type["emitter_playing"] if e["who"] == "A"]
    b_play = [e for e in by_type["emitter_playing"] if e["who"] == "B"]
    if (
        a_play
        and b_play
        and "_signal" in summary["users"].get("A", {})
        and "_signal" in summary["users"].get("B", {})
    ):
        lo = ns_to_samples(b_play[0]["t"] - ready) + int(0.3 * SAMPLE_RATE)
        hi = ns_to_samples(a_play[0]["t"] - ready) + int(2.7 * SAMPLE_RATE)
        rms = {
            w: float(np.sqrt((summary["users"][w]["_signal"][lo:hi] ** 2).mean()))
            for w in ("A", "B")
        }
        overlap_ok = hi > lo and all(v > 0.1 for v in rms.values())
        summary["overlap"] = {"window_s": (hi - lo) / SAMPLE_RATE, "rms": rms, "ok": overlap_ok}
        print(
            f"\nOverlap window {(hi - lo) / SAMPLE_RATE:.2f} s, RMS {rms}: "
            f"{'both present' if overlap_ok else 'NOT PRESERVED'}"
        )
        ok = ok and overlap_ok
    for w in summary["users"].values():
        w.pop("_signal", None)

    # Recorder-side latency from speaking start to first decrypted packet (#11653 check).
    first_pkt = {}
    for p in by_type["opus"]:
        first_pkt.setdefault(who_of.get(p["user"]), p["t"])
    print(
        "\nFirst decrypted packet after recorder ready:",
        {w: round((t - ready) / 1e9, 3) for w, t in first_pkt.items()},
    )
    summary["ok"] = ok
    summary["decrypt_failures"] = {f"{k[0]}:{k[1]}": v for k, v in fails.items()}
    summary["unmapped_packets"] = len(by_type["unmapped"])
    (directory / "summary.json").write_text(json.dumps(summary, indent=2, default=float))
    print(f"\nRESULT: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in ("tones", "analyze"):
        print(__doc__)
        return 2
    target = Path(sys.argv[2])
    if sys.argv[1] == "tones":
        write_tones(target)
        return 0
    return analyze(target)


if __name__ == "__main__":
    sys.exit(main())
