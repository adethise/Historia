"""Exit gate 5: killing STT leaves all source audio intact and retryable."""

import json
import subprocess
import sys
from pathlib import Path

from historia.core.clock import FakeClock
from historia.storage.atomic import sha256_file
from historia.transcription.run import transcribe_session
from tests.support.fake_stt import EnergyStt
from tests.transcription.test_run import _captured_session

CHILD = Path(__file__).resolve().parents[1] / "support" / "stt_child.py"


def test_kill_stt_worker_then_retry(tmp_path: Path) -> None:
    chronicle, s, _ = _captured_session(tmp_path)
    audio = {p: sha256_file(p) for p in s.vault.root.glob("audio/**/*.ogg")}
    proc = subprocess.Popen(
        [sys.executable, str(CHILD), str(chronicle.root), s.id], stdout=subprocess.PIPE, text=True
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "transcribing"
    proc.kill()
    proc.wait(timeout=10)

    assert {p: sha256_file(p) for p in audio} == audio
    m = s.vault.read_manifest()
    assert m["state"] == "transcribing"  # honest: the worker died mid-run
    killed_run = m["stt_runs"][-1]["id"]

    report = transcribe_session(chronicle, s.id, EnergyStt(), FakeClock())
    assert report.status == "completed"
    assert report.abandoned_runs == [killed_run]
    m = s.vault.read_manifest()
    assert m["state"] == "transcribed"
    assert [r["status"] for r in m["stt_runs"]] == ["abandoned", "completed"]
    killed_meta = json.loads((s.vault.root / "stt" / killed_run / "run.json").read_text())
    assert killed_meta["status"] == "abandoned"
    assert {p: sha256_file(p) for p in audio} == audio
