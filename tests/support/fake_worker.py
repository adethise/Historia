"""Stand-in for ``historia transcribe`` and ``historia classify`` used by GUI tests.

Runs the real CLI (same arguments, same output lines the window parses) with the
Whisper adapter replaced by the deterministic fake STT, and the model provider by the
fake model. ``FAKE_MODEL_MODE`` makes the fake model fail: "auth", or "window" (every
window whose text contains "porte").
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from historia import cli  # noqa: E402
from historia.skills import anthropic_provider  # noqa: E402
from historia.skills.provider import ProviderError  # noqa: E402
from historia.transcription import whisper  # noqa: E402
from tests.support.fake_model import FakeModel, good_answer  # noqa: E402
from tests.support.fake_stt import EnergyStt  # noqa: E402

whisper.FasterWhisperStt = lambda **kwargs: EnergyStt()  # type: ignore[assignment,misc]


def reply(request, _n):
    mode = os.environ.get("FAKE_MODEL_MODE", "")
    if mode == "auth":
        return ProviderError("auth", "the API key was not accepted")
    if mode == "window" and "porte" in request.user:
        return "{}"
    return good_answer(request)


class Provider(FakeModel):
    def __init__(self, key: str):
        super().__init__(reply)


anthropic_provider.AnthropicProvider = Provider  # type: ignore[assignment,misc]
cli.get_api_key = lambda: "unused"
sys.exit(cli.main(sys.argv[1:]))
