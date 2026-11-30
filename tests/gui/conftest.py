import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from historia.capture.discord import DiscordService  # noqa: E402
from historia.gui.services import AppServices  # noqa: E402
from historia.settings import SettingsStore  # noqa: E402

SUPPORT = Path(__file__).resolve().parents[1] / "support"


class TokenBox:
    def __init__(self, token: str | None):
        self.token = token

    def get(self) -> str | None:
        return self.token

    def set(self, token: str) -> None:
        self.token = token

    def clear(self) -> None:
        self.token = None


@pytest.fixture
def tokens() -> TokenBox:
    return TokenBox("test-token")


@pytest.fixture
def api_keys() -> TokenBox:
    return TokenBox(None)


@pytest.fixture
def dialogs() -> dict:
    return {"confirm": True, "notes": [], "text": None, "folder": None, "prompts": []}


def _no_network(url: str, offset: int):
    raise AssertionError(f"a test tried to download {url}")


@pytest.fixture
def services(tmp_path: Path, tokens: TokenBox, api_keys: TokenBox, dialogs: dict) -> AppServices:
    def factory() -> DiscordService:
        return DiscordService(
            command=[sys.executable, "-u", str(SUPPORT / "fake_sidecar.py"), "normal"]
        )

    def ask_text(parent: object, title: str, label: str) -> str | None:
        dialogs["prompts"].append(label)
        return dialogs["text"]

    store = SettingsStore(tmp_path / "settings.json")
    prefs = store.load()
    prefs.chronicles_root = str(tmp_path / "library")  # never the real Documents folder
    store.save(prefs)
    return AppServices(
        discord_factory=factory,
        get_token=tokens.get,
        set_token=tokens.set,
        clear_token=tokens.clear,
        get_api_key=api_keys.get,
        set_api_key=api_keys.set,
        clear_api_key=api_keys.clear,
        settings=store,
        worker_command=lambda: [sys.executable, str(SUPPORT / "fake_worker.py")],
        confirm=lambda parent, title, text: dialogs["confirm"],
        notify=lambda parent, title, text: dialogs["notes"].append((title, text)),
        ask_text=ask_text,
        ask_secret=ask_text,
        ask_folder=lambda parent, title: dialogs["folder"],
        ask_open_file=lambda parent, title: dialogs.get("file"),
        glossary_mirror_root=tmp_path / "appdata" / "glossaries",  # never the real APPDATA
        model_roots=lambda: [],  # never the real drives
        download_root=lambda: tmp_path / "HistoriaModels",
        open_url=_no_network,
    )
