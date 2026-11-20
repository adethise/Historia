"""Choose or create a Chronicle: the library holding one campaign's sessions."""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from historia.gui.services import AppServices, ui_ask_folder, ui_ask_text, ui_notify
from historia.storage.chronicle import Chronicle, ChronicleError

EXAMPLE_CAMPAIGN = "Strength of Thousands"
LIBRARY_FOLDER = "Historia Chronicles"


def folder_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip().rstrip(".")
    return cleaned or "Chronicle"


def default_chronicles_root() -> Path:
    """``Documents\\Historia Chronicles`` (wherever Windows puts Documents, e.g. OneDrive).

    Deliberately not ``Documents\\Historia``, a common place for this code's own
    repository: session evidence must never land inside a git checkout.
    """
    documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return Path(documents or Path.home() / "Documents") / LIBRARY_FOLDER


def unique_folder(parent: Path, name: str) -> Path:
    """``parent/name``, or ``parent/name (2)``, ``(3)``… if that folder is taken."""
    base = folder_name(name)
    candidate, n = parent / base, 2
    while candidate.exists():
        candidate, n = parent / f"{base} ({n})", n + 1
    return candidate


class ChroniclePage(QWidget):
    opened = Signal(object)  # Chronicle

    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        layout = QVBoxLayout(self)
        title = QLabel("Historia")
        font = QFont()
        font.setPointSize(22)
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        intro = QLabel(
            "Choose a <b>Chronicle</b>, the library for one campaign. Every session, "
            "recording, and transcript of that campaign lives in its folder."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(intro)
        row = QHBoxLayout()
        new_button = QPushButton("New Chronicle…")
        new_button.clicked.connect(self.new_chronicle)
        open_button = QPushButton("Open Chronicle…")
        open_button.clicked.connect(self.open_dialog)
        row.addWidget(new_button)
        row.addWidget(open_button)
        row.addStretch()
        layout.addLayout(row)
        where = QHBoxLayout()
        self.root_label = QLabel()
        self.root_label.setWordWrap(True)
        change = QPushButton("Change…")
        change.clicked.connect(self.change_root)
        where.addWidget(self.root_label, 1)
        where.addWidget(change)
        layout.addLayout(where)
        self._show_root()
        layout.addWidget(QLabel("Recent Chronicles:"))
        self.recent = QListWidget()
        self.recent.itemActivated.connect(lambda item: self.open_path(Path(item.data(256))))
        layout.addWidget(self.recent, 1)
        self.refresh_recent()

    def refresh_recent(self) -> None:
        self.recent.clear()
        for p in self.services.settings.load().recent_chronicles:
            try:
                name = Chronicle.open(Path(p)).name
            except (ChronicleError, OSError, ValueError):
                continue
            item = QListWidgetItem(f"{name}    —    {p}")
            item.setData(256, p)
            self.recent.addItem(item)

    # -- where new Chronicles go -------------------------------------------------------------

    def chronicles_root(self) -> Path:
        configured = self.services.settings.load().chronicles_root
        return Path(configured) if configured else default_chronicles_root()

    def _show_root(self) -> None:
        self.root_label.setText(f"New Chronicles are created in: {self.chronicles_root()}")

    def change_root(self) -> None:
        folder = ui_ask_folder(self.services, self, "Where should new Chronicles be created?")
        if not folder:
            return
        settings = self.services.settings.load()
        settings.chronicles_root = folder
        self.services.settings.save(settings)
        self._show_root()

    # -- create / open ----------------------------------------------------------------------

    def new_chronicle(self) -> Chronicle | None:
        """Ask only for the campaign name; the folder is created automatically."""
        name = ui_ask_text(
            self.services,
            self,
            "New Chronicle",
            f"Campaign name (for example: {EXAMPLE_CAMPAIGN}):",
        )
        if not name or not name.strip():
            return None
        root = self.chronicles_root()
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            ui_notify(self.services, self, "Cannot create Chronicle", str(e))
            return None
        return self.create(unique_folder(root, name), name.strip())

    def create(self, folder: Path, name: str) -> Chronicle | None:
        try:
            chronicle = Chronicle.create(folder, name, self.services.clock)
        except (ChronicleError, OSError) as e:
            ui_notify(self.services, self, "Cannot create Chronicle", str(e))
            return None
        self._opened(chronicle)
        return chronicle

    def open_dialog(self) -> None:
        folder = ui_ask_folder(self.services, self, "Open a Chronicle folder")
        if folder:
            self.open_path(Path(folder))

    def open_path(self, folder: Path) -> Chronicle | None:
        try:
            chronicle = Chronicle.open(folder)
        except (ChronicleError, OSError, ValueError) as e:
            ui_notify(self.services, self, "Not a Chronicle", str(e))
            return None
        self._opened(chronicle)
        return chronicle

    def _opened(self, chronicle: Chronicle) -> None:
        settings = self.services.settings.load()
        settings.remember_chronicle(chronicle.root)
        self.services.settings.save(settings)
        self.refresh_recent()
        self.opened.emit(chronicle)
