"""What the window needs from the outside world, injectable for tests."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from historia.capture.discord import DiscordService
from historia.core.clock import Clock, SystemClock
from historia.secrets_store import (
    clear_api_key,
    clear_token,
    get_api_key,
    get_token,
    set_api_key,
    set_token,
)
from historia.settings import SettingsStore
from historia.skills.downloads import OpenUrl, open_url
from historia.skills.model_catalog import default_download_root, default_roots


def default_transcribe_command() -> list[str]:
    return [sys.executable, "-m", "historia"]


def default_audio_output() -> object:
    """The review's audio output (ADR 0011). Raises PlaybackUnavailable."""
    from historia.playback.sd_output import SoundDeviceOutput

    return SoundDeviceOutput()


@dataclass
class AppServices:
    discord_factory: Callable[[], DiscordService] = DiscordService
    get_token: Callable[[], str | None] = get_token
    set_token: Callable[[str], None] = set_token
    clear_token: Callable[[], None] = clear_token
    get_api_key: Callable[[], str | None] = get_api_key
    set_api_key: Callable[[str], None] = set_api_key
    clear_api_key: Callable[[], None] = clear_api_key
    settings: SettingsStore = field(default_factory=SettingsStore)
    clock: Clock = field(default_factory=SystemClock)
    #: argv prefix for the transcription worker process (``historia`` CLI).
    worker_command: Callable[[], list[str]] = default_transcribe_command
    #: Audio output for review playback; may raise PlaybackUnavailable.
    audio_output: Callable[[], object] = default_audio_output
    #: Where the per-user glossary mirror lives (None: %APPDATA%\Historia\glossaries).
    glossary_mirror_root: Path | None = None
    #: Local models (ADR 0016): folders searched for installed ones, the folder offered
    #: for downloads, and how files are fetched.
    model_roots: Callable[[], list[Path]] = default_roots
    download_root: Callable[[], Path] = default_download_root
    open_url: OpenUrl = open_url
    #: Modal dialogs go through these so tests can answer them.
    confirm: Callable[[object, str, str], bool] | None = None
    notify: Callable[[object, str, str], None] | None = None
    ask_text: Callable[[object, str, str], str | None] | None = None
    ask_secret: Callable[[object, str, str], str | None] | None = None
    ask_folder: Callable[[object, str], str | None] | None = None
    ask_open_file: Callable[[object, str], str | None] | None = None


def ui_confirm(services: AppServices, parent: object, title: str, text: str) -> bool:
    if services.confirm is not None:
        return services.confirm(parent, title, text)
    from PySide6.QtWidgets import QMessageBox

    answer = QMessageBox.question(parent, title, text)  # type: ignore[arg-type]
    return answer == QMessageBox.StandardButton.Yes


def ui_notify(services: AppServices, parent: object, title: str, text: str) -> None:
    if services.notify is not None:
        services.notify(parent, title, text)
        return
    from PySide6.QtWidgets import QMessageBox

    QMessageBox.information(parent, title, text)  # type: ignore[arg-type]


def ui_ask_text(services: AppServices, parent: object, title: str, label: str) -> str | None:
    if services.ask_text is not None:
        return services.ask_text(parent, title, label)
    from PySide6.QtWidgets import QInputDialog

    text, ok = QInputDialog.getText(parent, title, label)  # type: ignore[arg-type]
    return text if ok else None


def ui_ask_secret(services: AppServices, parent: object, title: str, label: str) -> str | None:
    """Like ``ui_ask_text`` with the input hidden."""
    if services.ask_secret is not None:
        return services.ask_secret(parent, title, label)
    from PySide6.QtWidgets import QInputDialog, QLineEdit

    text, ok = QInputDialog.getText(parent, title, label, QLineEdit.EchoMode.Password)  # type: ignore[arg-type]
    return text if ok else None


def ui_ask_folder(services: AppServices, parent: object, title: str) -> str | None:
    if services.ask_folder is not None:
        return services.ask_folder(parent, title)
    from PySide6.QtWidgets import QFileDialog

    return QFileDialog.getExistingDirectory(parent, title) or None  # type: ignore[arg-type]


def ui_ask_open_file(
    services: AppServices, parent: object, title: str, pattern: str = "Glossary (*.jsonl)"
) -> str | None:
    if services.ask_open_file is not None:
        return services.ask_open_file(parent, title)
    from PySide6.QtWidgets import QFileDialog

    path, _ = QFileDialog.getOpenFileName(parent, title, "", pattern)  # type: ignore[arg-type]
    return path or None
