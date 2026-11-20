"""Regenerate the synthetic speech fixtures (Windows only, needs System.Speech).

    uv run python tests/fixtures/speech/make_fixtures.py

The fixtures are machine-synthesized with Windows' built-in SAPI voices (no real
person's voice) and stored as 48 kHz stereo Ogg Opus in 20 ms packets, the same
shape Discord delivers. They exist only to test transcription.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import av
import numpy as np

from historia.capture.ogg import OggOpusStream

HERE = Path(__file__).resolve().parent
PHRASES = {
    "a_dragon.ogg": ("Microsoft David Desktop", "The dragon sleeps beneath the mountain."),
    "b_midnight.ogg": ("Microsoft Zira Desktop", "We should sneak past it at midnight."),
}


def synthesize(voice: str, text: str, wav: Path) -> None:
    script = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        f"$s.SelectVoice('{voice}'); $s.SetOutputToWaveFile('{wav}');"
        f"$s.Speak('{text}'); $s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)  # noqa: S607


def opus_packets(wav: Path) -> list[bytes]:
    with av.open(str(wav)) as src:
        resampler = av.AudioResampler(format="s16", layout="stereo", rate=48_000)
        pcm = [
            f.to_ndarray().reshape(-1)
            for frame in src.decode(audio=0)
            for f in resampler.resample(frame)
        ]
    data = np.concatenate(pcm)
    lead = np.zeros(2 * 48_000 // 5, dtype=np.int16)  # 200 ms of lead-in
    data = np.concatenate([lead, data, lead])
    n = len(data) // 2 // 960 * 960
    ctx = av.CodecContext.create("libopus", "w")
    ctx.sample_rate, ctx.layout, ctx.format, ctx.bit_rate = 48_000, "stereo", "s16", 64_000
    packets: list[bytes] = []
    for i in range(0, n, 960):
        frame = av.AudioFrame.from_ndarray(
            data[2 * i : 2 * (i + 960)].reshape(1, -1), format="s16", layout="stereo"
        )
        frame.sample_rate, frame.pts = 48_000, i
        packets.extend(bytes(p) for p in ctx.encode(frame))
    packets.extend(bytes(p) for p in ctx.encode(None))
    return packets[: n // 960]


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        for name, (voice, text) in PHRASES.items():
            wav = Path(tmp) / "x.wav"
            synthesize(voice, text, wav)
            stream = OggOpusStream(serial=len(name))
            out = stream.headers()
            for p in opus_packets(wav):
                stream.add(p, 960)
            out += stream.take_pages(eos=True)
            (HERE / name).write_bytes(out)
            print(f"wrote {name} ({len(out)} bytes): {text}")


if __name__ == "__main__":
    main()
