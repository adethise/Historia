"""Progress reporting and the GPU-only policy.

Guards: an operator left without any sign of progress for hours, a run record that
claims a device it did not use, and a silent multi-hour CPU fallback.
"""

import json
import re
import sys
from pathlib import Path

import pytest

from historia import cli
from historia.core.clock import FakeClock
from historia.transcription import whisper
from historia.transcription.run import RunProgress, transcribe_session
from historia.transcription.whisper import FasterWhisperStt, SttDeviceError
from tests.support.fake_stt import EnergyStt
from tests.transcription.test_run import _captured_session


class LoadingStt(EnergyStt):
    """Reports a different device once loaded, like a real adapter."""

    def __init__(self) -> None:
        super().__init__()
        self.loaded = False

    def load(self) -> None:
        self.loaded = True

    def describe(self) -> dict:
        return {
            "provider": "fake",
            "model": "none",
            "device": "gpu-after-load" if self.loaded else "unknown",
        }


def test_progress_is_monotonic_and_covers_every_stage(tmp_path: Path) -> None:
    chronicle, s, _ = _captured_session(tmp_path)
    seen: list[RunProgress] = []
    report = transcribe_session(
        chronicle, s.id, LoadingStt(), FakeClock(), window_s=2, overlap_s=2, progress=seen.append
    )
    assert report.status == "completed"
    fractions = [p.fraction for p in seen]
    assert fractions == sorted(fractions)
    assert fractions[-1] == 1.0
    stages = list(dict.fromkeys(p.stage for p in seen))
    assert stages == ["checking audio", "loading model", "transcribing", "exporting", "done"]
    tracks = {p.track_index for p in seen if p.stage == "transcribing"}
    assert tracks == {1, 2, 3} and all(p.track_count == 3 for p in seen)
    mid = [p for p in seen if p.stage == "transcribing" and 0 < p.fraction < 1]
    assert len(mid) > 5  # fine-grained, not one update per track
    assert seen[-1].audio_total_s > 0


def test_run_records_the_device_actually_used(tmp_path: Path) -> None:
    chronicle, s, _ = _captured_session(tmp_path)
    report = transcribe_session(chronicle, s.id, LoadingStt(), FakeClock())
    meta = json.loads((s.vault.root / "stt" / report.run_id / "run.json").read_text())
    assert meta["stt"]["device"] == "gpu-after-load"


def test_run_records_how_long_it_took(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    chronicle, s, _ = _captured_session(tmp_path)
    with caplog.at_level("INFO", logger="historia.transcription.run"):
        report = transcribe_session(chronicle, s.id, LoadingStt(), FakeClock())
    assert report.duration_s > 0 and report.audio_s > 0 and report.speed_x
    meta = json.loads((s.vault.root / "stt" / report.run_id / "run.json").read_text())
    timing = meta["timing"]
    assert set(timing) == {"duration_s", "model_load_s", "audio_s", "speed_x"}
    assert timing["audio_s"] == round(report.audio_s, 1)
    assert "duration_s" in s.vault.read_manifest()["stt_runs"][-1]
    assert any("completed in 0:00:" in r.getMessage() for r in caplog.records)


def test_failed_run_records_how_long_it_ran(tmp_path: Path) -> None:
    chronicle, s, _ = _captured_session(tmp_path)
    report = transcribe_session(chronicle, s.id, EnergyStt(fail_on_call=2), FakeClock())
    assert report.status == "failed"
    meta = json.loads((s.vault.root / "stt" / report.run_id / "run.json").read_text())
    assert meta["timing"]["duration_s"] >= 0


def test_format_duration() -> None:
    from historia.transcription.run import format_duration

    assert format_duration(0) == "0:00:00"
    assert format_duration(3545.6) == "0:59:06"
    assert format_duration(4 * 3600 + 62) == "4:01:02"


def test_no_gpu_is_an_error_not_a_cpu_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(whisper, "cuda_device_count", lambda: 0)
    with pytest.raises(SttDeviceError, match="No usable NVIDIA GPU"):
        FasterWhisperStt(device="auto")
    with pytest.raises(SttDeviceError):
        FasterWhisperStt(device="cuda")


def test_missing_cuda_libraries_fail_at_load_with_instructions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import faster_whisper

    monkeypatch.setattr(whisper, "cuda_device_count", lambda: 1)

    class BrokenModel:
        def __init__(self, *a, **k) -> None:
            pass

        def transcribe(self, *a, **k):
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")

    monkeypatch.setattr(faster_whisper, "WhisperModel", BrokenModel)
    stt = FasterWhisperStt(model="tiny")
    with pytest.raises(SttDeviceError) as err:
        stt.load()
    message = str(err.value)
    assert "cublas64_12.dll" in message and "install.ps1" in message
    assert stt.device == "cuda"  # never silently switched


def test_cpu_must_be_explicit_and_carries_a_warning() -> None:
    stt = FasterWhisperStt(model="tiny", device="cpu")
    assert stt.device == "cpu" and stt.warning and "very slow" in stt.warning
    assert stt.describe()["warning"] == stt.warning


def test_cli_progress_lines_and_device_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    printer = cli.ProgressPrinter(stt=object(), interval_s=0)
    printer(RunProgress("loading model", 0.0))
    printer(RunProgress("transcribing", 0.25, 1, 2, 30, 120, 10, 30, 3.0))
    out = capsys.readouterr().out
    assert "stage: loading model" in out
    assert "progress: 25.0% | track 1/2 | 0:00:10 elapsed | ~0:00:30 left | 3.0x real time" in out

    chronicle, s, _ = _captured_session(tmp_path)

    def no_gpu(**kwargs):
        raise SttDeviceError("No usable NVIDIA GPU was found for transcription.")

    monkeypatch.setattr(whisper, "FasterWhisperStt", no_gpu)
    code = cli.main(["transcribe", "--chronicle", str(chronicle.root), "--session", s.id])
    assert code == 3
    assert "ERROR: No usable NVIDIA GPU" in capsys.readouterr().out
    assert s.vault.read_manifest()["state"] == "captured"  # nothing was touched


def test_cli_accepts_several_sessions(tmp_path: Path, monkeypatch, capsys) -> None:
    chronicle, s, _ = _captured_session(tmp_path)
    monkeypatch.setattr(whisper, "FasterWhisperStt", lambda **k: EnergyStt())
    code = cli.main(
        ["transcribe", "--chronicle", str(chronicle.root), "--session", s.id, "--session", s.id]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert out.count("session: 1/1") == 1  # duplicates collapsed
    assert re.search(r"done: \d+ segment\(s\) in 0:00:\d\d, [0-9.]+x real time, run ", out)
    assert re.search(r"^finished: 1 session\(s\) in 0:00:\d\d$", out, re.M)
    assert sys.modules["historia.transcription.whisper"] is whisper
