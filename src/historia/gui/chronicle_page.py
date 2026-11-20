"""Choose or create a Chronicle: the library holding one campaign's sessions."""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import Qt, Signal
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


def folder_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip().rstrip(".")
    return cleaned or "Chronicle"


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

    def new_chronicle(self) -> None:
        name = ui_ask_text(
            self.services, self, "New Chronicle", "Campaign name (for example: Curse of Strahd):"
        )
        if not name or not name.strip():
            return
        parent = ui_ask_folder(self.services, self, "Where should the Chronicle folder go?")
        if not parent:
            return
        self.create(Path(parent) / folder_name(name), name.strip())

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
