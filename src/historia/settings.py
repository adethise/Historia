"""Per-user application settings: ``%APPDATA%\\Historia\\settings.json``.

Holds conveniences only (recent Chronicles, last server/channel, STT model). Never
evidence and never secrets: the bot token lives in Windows Credential Manager.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from historia.storage.atomic import replace_file

MAX_RECENT = 8


def default_settings_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "Historia" / "settings.json"


@dataclass
class Settings:
    recent_chronicles: list[str] = field(default_factory=list)
    last_guild_id: str = ""
    last_channel_id: str = ""
    stt_model: str = "auto"
    stt_language: str = ""
    stt_device: str = "auto"  # "auto" requires an NVIDIA GPU; "cpu" is an explicit opt-in
    #: Where "New Chronicle" creates folders; empty means Documents\Historia Chronicles.
    chronicles_root: str = ""
    #: Author recorded on review corrections (Phase 2). A name, not an account.
    reviewer_name: str = ""
    #: Local language model for classification (Phase 3, ADR 0016): a GGUF file run by
    #: llama.cpp's llama-server, or a model server already running on this computer.
    llm_server_exe: str = ""
    llm_model_file: str = ""
    llm_server_url: str = ""
    llm_context: int = 32768
    #: Where the tested models and llama.cpp are downloaded to (empty: not chosen yet).
    llm_models_root: str = ""

    def remember_chronicle(self, path: Path) -> None:
        p = str(path)
        self.recent_chronicles = [p] + [r for r in self.recent_chronicles if r != p]
        del self.recent_chronicles[MAX_RECENT:]


class SettingsStore:
    def __init__(self, path: Path | None = None):
        self.path = path or default_settings_path()

    def load(self) -> Settings:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return Settings()
        known = {k: v for k, v in data.items() if k in Settings.__dataclass_fields__}
        return Settings(**known)

    def save(self, settings: Settings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        replace_file(self.path, (json.dumps(asdict(settings), indent=2) + "\n").encode("utf-8"))
