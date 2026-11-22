"""Child process for the kill-STT test: starts a slow transcription, then is killed.

Usage: python stt_child.py <chronicle dir> <session id>
Prints "transcribing" once the first window reaches the (slow) fake STT.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from historia.core.clock import FakeClock  # noqa: E402
from historia.storage.chronicle import Chronicle  # noqa: E402
from historia.transcription.run import transcribe_session  # noqa: E402
from tests.support.fake_stt import EnergyStt  # noqa: E402


def announce(call: int) -> None:
    if call == 1:
        print("transcribing", flush=True)


transcribe_session(
    Chronicle.open(Path(sys.argv[1])),
    sys.argv[2],
    EnergyStt(delay_s=60, on_call=announce),
    FakeClock(),
)
