"""Get llama.cpp and the tested models (ADR 0016, amendment of 2026-11-30).

The only place where Historia downloads anything: on request, after a confirmation
that names the size and the sites, never while connected to a voice channel.
Downloads resume after Cancel and are refused unless their checksum is exact.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from historia.gui.services import AppServices, ui_ask_folder, ui_confirm
from historia.gui.tasks import run_async
from historia.skills import model_catalog as C
from historia.skills.downloads import (
    DownloadCancelled,
    DownloadError,
    fetch,
    free_space,
    install_runtime,
    is_verified,
)

SITES = "huggingface.co and github.com"


@dataclass(frozen=True)
class Item:
    key: str
    title: str
    size: int
    note: str
    recommended: bool = False

    def installed(self, root: Path) -> bool:
        if self.key == "llama.cpp":
            return (C.runtime_dir(root, C.LLAMA_CPP) / C.SERVER_EXE).is_file()
        model = next(m for m in C.MODELS if m.key == self.key)
        return is_verified(C.model_path(root, model), model.download)

    def partial(self, root: Path) -> bool:
        if self.key == "llama.cpp":
            return any(
                (root / C.DOWNLOADS_DIR / (a.name + ".part")).exists() for a in C.LLAMA_CPP.archives
            )
        model = next(m for m in C.MODELS if m.key == self.key)
        path = C.model_path(root, model)
        return path.with_name(path.name + ".part").exists()


ITEMS: tuple[Item, ...] = (
    Item("llama.cpp", f"llama.cpp {C.LLAMA_CPP.tag} (llama-server)", C.LLAMA_CPP.size,
         C.LLAMA_CPP.note),
    *(Item(m.key, m.title, m.download.size, m.note, m.recommended) for m in C.MODELS),
)  # fmt: skip


class ModelDownloadDialog(QDialog):
    #: Emitted on the UI thread after files were installed: the models folder.
    installed = Signal(object)
    _progressed = Signal(int, int, str)  # from the download thread

    def __init__(
        self,
        services: AppServices,
        recording_active: Callable[[], bool] = lambda: False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.services = services
        self.recording_active = recording_active
        self._cancel = threading.Event()
        self.running = False
        self.setWindowTitle("Download a local model")
        self.resize(860, 440)
        v = QVBoxLayout(self)
        intro = QLabel(
            "Classification needs llama.cpp (the program that runs a model) and one model "
            "file. These are the ones Historia was tested with. Files come from "
            f"{SITES}; nothing about you or your sessions is sent. Each file is checked "
            "against its known checksum, and a stopped download resumes where it stopped."
        )
        intro.setWordWrap(True)
        v.addWidget(intro)
        row = QHBoxLayout()
        row.addWidget(QLabel("Folder"))
        prefs = services.settings.load()
        self.folder = QLineEdit(prefs.llm_models_root or str(services.download_root()))
        self.folder.textChanged.connect(self._update)
        row.addWidget(self.folder, 1)
        self.browse = QPushButton("Browse…")
        self.browse.clicked.connect(self.browse_folder)
        row.addWidget(self.browse)
        v.addLayout(row)

        self.table = QTableWidget(len(ITEMS), 4)
        self.table.setHorizontalHeaderLabels(["Download", "Size", "State", "Notes"])
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for col in (0, 1, 2):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        root = self.root()
        for r, item in enumerate(ITEMS):
            title = QTableWidgetItem(item.title)
            title.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            wanted = item.key == "llama.cpp" or item.recommended
            title.setCheckState(
                Qt.CheckState.Checked
                if wanted and not item.installed(root)
                else Qt.CheckState.Unchecked
            )
            self.table.setItem(r, 0, title)
            self.table.setItem(r, 1, _cell(C.gb(item.size)))
            self.table.setItem(r, 2, _cell(""))
            note = _cell(item.note)
            note.setToolTip(item.note)
            self.table.setItem(r, 3, note)
        self.table.itemChanged.connect(self._update)
        v.addWidget(self.table, 1)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        v.addWidget(self.progress)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        row = QHBoxLayout()
        self.summary = QLabel("")
        row.addWidget(self.summary, 1)
        self.download_button = QPushButton("Download")
        self.download_button.clicked.connect(self.download)
        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("Stop now; downloading again resumes where it stopped")
        self.stop_button.clicked.connect(self.stop)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        for b in (self.download_button, self.stop_button, self.close_button):
            row.addWidget(b)
        v.addLayout(row)
        self._progressed.connect(self._show_progress)
        self._update()

    # -- state ----------------------------------------------------------------------------

    def root(self) -> Path:
        return Path(self.folder.text().strip() or ".")

    def chosen(self) -> list[Item]:
        root = self.root()
        return [
            item
            for r, item in enumerate(ITEMS)
            if self.table.item(r, 0).checkState() == Qt.CheckState.Checked
            and not item.installed(root)
        ]

    def _update(self, *_args: object) -> None:
        root = self.root()
        self.table.blockSignals(True)
        for r, item in enumerate(ITEMS):
            state = (
                "installed"
                if item.installed(root)
                else "partly downloaded"
                if item.partial(root)
                else ""
            )
            self.table.item(r, 2).setText(state)
        self.table.blockSignals(False)
        chosen = self.chosen()
        size = sum(i.size for i in chosen)
        try:
            free = f", {C.gb(free_space(root))} free in that folder's drive"
        except OSError:
            free = ""
        self.summary.setText(f"{len(chosen)} to download, {C.gb(size)}{free}")
        self.download_button.setEnabled(bool(chosen) and not self.running)
        self.stop_button.setEnabled(self.running)
        self.folder.setEnabled(not self.running)
        self.browse.setEnabled(not self.running)
        self.table.setEnabled(not self.running)

    def browse_folder(self) -> None:
        path = ui_ask_folder(self.services, self, "Folder for local models")
        if path:
            self.folder.setText(path)

    def _say(self, text: str, *, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setStyleSheet("color: #b00020;" if error else "")

    # -- downloading ----------------------------------------------------------------------

    def download(self) -> None:
        chosen = self.chosen()
        if not chosen or self.running:
            return
        if self.recording_active():
            self._say(
                "Not while connected to a voice channel: a large download could disturb the "
                "recording. Download after leaving the channel.",
                error=True,
            )
            return
        root = self.root()
        size = sum(i.size for i in chosen)
        names = ", ".join(i.title for i in chosen)
        if not ui_confirm(
            self.services,
            self,
            "Download",
            f"Download {names} ({C.gb(size)}) from {SITES} into {root}?\n\n"
            "This can take a while. You can stop it; it resumes later.",
        ):
            return
        prefs = self.services.settings.load()
        prefs.llm_models_root = str(root)
        self.services.settings.save(prefs)
        self._cancel.clear()
        self.running = True
        self.progress.setVisible(True)
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self._update()
        open_url = self.services.open_url
        cancelled = self._cancel.is_set

        def work() -> Path:
            for item in chosen:

                def progress(done: int, total: int, title: str = item.title) -> None:
                    self._progressed.emit(done // 1_000_000, max(1, total // 1_000_000), title)

                if item.key == "llama.cpp":
                    install_runtime(
                        C.LLAMA_CPP, root, progress=progress, cancelled=cancelled,
                        open_url=open_url,
                    )  # fmt: skip
                else:
                    model = next(m for m in C.MODELS if m.key == item.key)
                    fetch(
                        model.download, C.model_path(root, model), progress=progress,
                        cancelled=cancelled, open_url=open_url,
                    )  # fmt: skip
            return root

        run_async(work, self._done, self._failed, owner=self)

    def _show_progress(self, done_mb: int, total_mb: int, title: str) -> None:
        self.progress.setValue(int(1000 * done_mb / total_mb))
        self._say(f"{title}: {done_mb / 1000:.1f} of {total_mb / 1000:.1f} GB")

    def stop(self) -> None:
        self._cancel.set()

    def _finish(self) -> None:
        self.running = False
        self.progress.setVisible(False)
        self._update()

    def _done(self, root: Path) -> None:
        self._finish()
        self._say("Done: every file was downloaded and checked.")
        self.installed.emit(root)

    def _failed(self, error: Exception) -> None:
        self._finish()
        if isinstance(error, DownloadCancelled):
            self._say("Stopped. Download again to resume where it stopped.")
        elif isinstance(error, (DownloadError, OSError)):
            self._say(f"Not finished: {error}", error=True)
        else:
            self._say(f"Not finished: unexpected error {error!r}", error=True)
        self.installed.emit(self.root())  # whatever did finish is usable

    def reject(self) -> None:
        self._cancel.set()  # a running download stops at its next block, kept for resuming
        super().reject()


def _cell(text: str) -> QTableWidgetItem:
    cell = QTableWidgetItem(text)
    cell.setFlags(Qt.ItemFlag.ItemIsEnabled)
    return cell
