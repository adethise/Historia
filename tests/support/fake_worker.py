"""Stand-in for ``historia transcribe`` used by GUI tests: same arguments, fake STT."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from historia.core.clock import SystemClock  # noqa: E402
from historia.storage.chronicle import Chronicle  # noqa: E402
from historia.transcription.run import transcribe_session  # noqa: E402
from tests.support.fake_stt import EnergyStt  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("command")
p.add_argument("--chronicle")
p.add_argument("--session")
p.add_argument("--model")
p.add_argument("--language")
a = p.parse_args()
assert a.command == "transcribe"
report = transcribe_session(
    Chronicle.open(Path(a.chronicle)), a.session, EnergyStt(), SystemClock()
)
print(f"fake worker: {report.status}, {report.segments} segments, model={a.model}", flush=True)
sys.exit(0 if report.status == "completed" else 1)
