"""Logging policy. Guards: a bot token or speech content reaching a log file."""

import logging
from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.logs import setup_logging
from historia.transcription.run import transcribe_session
from tests.support.fake_stt import EnergyStt
from tests.transcription.test_run import _captured_session

FAKE_TOKEN = "M" + "a" * 25 + "." + "b" * 6 + "." + "c" * 30


@pytest.fixture
def log_file(tmp_path: Path):
    path = setup_logging(console=False, log_dir=tmp_path / "logs")
    assert path is not None
    yield path
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_historia", False):
            h.close()
            root.removeHandler(h)


def _flush() -> None:
    for h in logging.getLogger().handlers:
        h.flush()


def test_tokens_are_redacted_in_messages_args_and_tracebacks(log_file: Path) -> None:
    log = logging.getLogger("historia.test")
    log.info("plain %s", FAKE_TOKEN)
    log.warning(f"inline {FAKE_TOKEN}")
    try:
        raise RuntimeError(f"failed with {FAKE_TOKEN}")
    except RuntimeError:
        log.exception("boom")
    _flush()
    text = log_file.read_text(encoding="utf-8")
    assert FAKE_TOKEN not in text
    assert text.count("[REDACTED]") >= 3


def test_recording_and_transcription_never_log_speech(log_file: Path, tmp_path: Path) -> None:
    logging.getLogger().setLevel(logging.DEBUG)
    chronicle, s, _ = _captured_session(tmp_path)
    report = transcribe_session(chronicle, s.id, EnergyStt(), FakeClock())
    assert report.status == "completed"
    _flush()
    text = log_file.read_text(encoding="utf-8")
    assert "session_created" in text or "state_changed" in text  # transitions are logged
    assert "speech 1" not in text  # transcript text is not
    transcript = (s.vault.root / "transcript" / "transcript.md").read_text(encoding="utf-8")
    assert "speech 1" in transcript  # (sanity: the text exists, just not in logs)
