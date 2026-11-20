"""Logging policy: state transitions and errors, never tokens or speech content.

Every handler gets ``RedactingFilter``, which scrubs token-shaped strings from the
fully formatted message (arguments included). Transcript text is never passed to a
logger in the first place; ``tests/test_logs.py`` checks both.

The log file lives at ``%LOCALAPPDATA%\\Historia\\logs\\historia.log`` (rotating,
5 x 2 MB): outside every Chronicle, so it never travels with session evidence.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
from pathlib import Path

from historia.redaction import redact

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string must not drop the record
            message = str(record.msg)
        record.msg, record.args = redact(message), None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


def default_log_dir() -> Path:
    override = os.environ.get("HISTORIA_LOG_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "state")
    return Path(base) / "Historia" / "logs"


def setup_logging(
    *, verbose: bool = False, console: bool = True, log_dir: Path | None = None
) -> Path | None:
    """Configure the root logger once. Returns the log file path (if any)."""
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_historia", False):
            root.removeHandler(h)
    root.setLevel(logging.INFO)
    redactor = RedactingFilter()
    path: Path | None = None
    target = log_dir if log_dir is not None else default_log_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
        path = target / "historia.log"
        file_handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=2_000_000, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter(FORMAT))
        file_handler.setLevel(logging.INFO)
        file_handler.addFilter(redactor)
        file_handler._historia = True  # type: ignore[attr-defined]
        root.addHandler(file_handler)
    except OSError:
        path = None
    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter(FORMAT))
        stream.setLevel(logging.INFO if verbose else logging.WARNING)
        stream.addFilter(redactor)
        stream._historia = True  # type: ignore[attr-defined]
        root.addHandler(stream)
    return path
