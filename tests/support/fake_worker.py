"""Stand-in for ``historia transcribe`` and ``historia classify`` used by GUI tests.

Runs the real CLI (same arguments, same output lines the window parses) with the
Whisper adapter replaced by the deterministic fake STT. Classification needs no stand-in:
tests point it at ``tests.support.fake_local_server``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from historia import cli  # noqa: E402
from historia.transcription import whisper  # noqa: E402
from tests.support.fake_stt import EnergyStt  # noqa: E402

whisper.FasterWhisperStt = lambda **kwargs: EnergyStt()  # type: ignore[assignment,misc]
sys.exit(cli.main(sys.argv[1:]))
