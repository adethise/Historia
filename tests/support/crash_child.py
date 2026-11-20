"""Child process for the recovery test: records, then waits to be killed mid-chunk.

Usage: python crash_child.py <chronicle dir>
Records one consenting speaker for 7.3 s of fake time with 5 s chunks, so chunk 1
is committed and chunk 2 is a .partial with two fsynced 1 s pages. Prints the session
id and "ready", then sleeps until killed.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from historia.core.clock import FakeClock  # noqa: E402
from historia.core.models import ConsentState  # noqa: E402
from historia.recording.session import RecordingSession  # noqa: E402
from historia.storage.chronicle import Chronicle  # noqa: E402
from tests.support.fake_capture import FakeControl, Speaker, run  # noqa: E402


def main() -> None:
    clock = FakeClock()
    chronicle = Chronicle.open(Path(sys.argv[1]))
    session = RecordingSession(chronicle, "Crash test", FakeControl(), clock, chunk_seconds=5)
    alice = Speaker("1", "Alice", 11)
    session.connected([alice.member])
    session.set_consent("1", ConsentState.CONSENTED)
    session.start()
    run(session, clock, 7.3, [alice])
    print(session.id, flush=True)
    print("ready", flush=True)
    time.sleep(120)


if __name__ == "__main__":
    main()
