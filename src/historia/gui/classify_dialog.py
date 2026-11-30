"""Before a classification: who plays whom, and which local model (ADR 0016).

Classification runs on this computer: a local language model labels the transcript and
nothing is sent anywhere. Saving records the roles and the model choice; starting hands
the options to the Discourse tab, which launches the worker.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from historia.gui.model_download_dialog import ModelDownloadDialog
from historia.gui.services import AppServices, ui_ask_open_file
from historia.review.base import BaseError
from historia.review.glossary import Glossary
from historia.review.session import ReviewError, ReviewSession
from historia.skills import model_catalog, table
from historia.skills.classify.run import ClassifyError, Prepared, estimate, prepare
from historia.skills.classify.windows import WindowParams
from historia.skills.local_provider import LocalProvider, check_local
from historia.skills.provider import ProviderError
from historia.storage.chronicle import Chronicle

ROLE_LABELS = (("unknown", "not set"), ("gm", "Game master"), ("player", "Player"))
START, RUNNING = "start", "running"
EXPLANATION = (
    "Classification runs <b>on this computer</b> with a local language model: nothing is "
    "sent anywhere. Saying who is game master and who plays whom helps the model tell "
    "narration from proposals. It takes a while (a minute or more per part of the "
    "session) and uses the graphics card: avoid running it during a recording or a "
    "transcription."
)


@dataclass(frozen=True)
class Choice:
    args: tuple[str, ...]  # local-model arguments for ``historia classify``
    pilot: tuple[int, ...]


def pilot_windows(count: int) -> tuple[int, ...]:
    """Three windows: near the start, in the middle, near the end."""
    if count <= 3:
        return tuple(range(1, count + 1))
    return tuple(sorted({1 + count // 6, 1 + count // 2, count - count // 6}))


def models_near(model_file: str) -> list[str]:
    """The .gguf files in the same folder (of a split model, only its first part)."""
    if not model_file:
        return []
    folder = Path(model_file).parent
    if not folder.is_dir():
        return []
    return [str(p) for p in sorted(folder.glob("*.gguf")) if model_catalog.is_first_part(p)]


def model_note(model_file: str) -> str:
    """What the tests said about a model file, by its name."""
    if not model_file.strip():
        return "No model chosen: “Download…” gets llama.cpp and a tested model."
    m = model_catalog.by_file(model_file)
    if m is None:
        return "Not one of the tested models (any GGUF model can be used)."
    return f"Tested: {m.note}"


class ClassifyDialog(QDialog):
    def __init__(
        self,
        services: AppServices,
        chronicle: Chronicle,
        review: ReviewSession,
        author: str,
        glossary: Glossary | None = None,
        parent: QWidget | None = None,
        recording_active: Callable[[], bool] = lambda: False,
    ):
        super().__init__(parent)
        self.services = services
        self.recording_active = recording_active
        self.chronicle = chronicle
        self.review = review
        self.author = author
        self.glossary = glossary
        self.choice: Choice | None = None
        self.prepared: Prepared | None = None
        self.setWindowTitle("Classify the discourse")
        self.resize(820, 560)
        v = QVBoxLayout(self)
        text = QLabel(EXPLANATION)
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(text)

        self.people = review.participants()
        roles = table.load_roles(chronicle)
        self.table = QTableWidget(len(self.people), 3)
        self.table.setHorizontalHeaderLabels(["Person", "Role", "Characters (comma between)"])
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for col in (0, 1):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.role: list[QComboBox] = []
        self.characters: list[QLineEdit] = []
        for row, p in enumerate(self.people):
            name = QTableWidgetItem(p.get("display_name") or p["id"])
            name.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.table.setItem(row, 0, name)
            known = roles.get(p.get("discord_user_id", ""), table.Role())
            combo = QComboBox()
            for key, label in ROLE_LABELS:
                combo.addItem(label, key)
            combo.setCurrentIndex(max(0, combo.findData(known.role)))
            combo.currentIndexChanged.connect(self._changed)
            self.role.append(combo)
            self.table.setCellWidget(row, 1, combo)
            edit = QLineEdit(", ".join(known.characters))
            edit.textEdited.connect(self._changed)
            self.characters.append(edit)
            self.table.setCellWidget(row, 2, edit)
        v.addWidget(self.table, 1)

        prefs = services.settings.load()
        grid = QGridLayout()
        grid.addWidget(QLabel("Model"), 0, 0)
        self.how = QComboBox()
        self.how.addItem("Start llama-server with a model file", START)
        self.how.addItem("Use a model server already running on this computer", RUNNING)
        self.how.setCurrentIndex(1 if prefs.llm_server_url and not prefs.llm_model_file else 0)
        self.how.currentIndexChanged.connect(self._how_changed)
        grid.addWidget(self.how, 0, 1, 1, 2)
        grid.addWidget(QLabel("Model file (.gguf)"), 1, 0)
        self.model_file = QComboBox()
        self.model_file.setEditable(True)
        self.model_file.addItems(models_near(prefs.llm_model_file))
        self.model_file.setCurrentText(prefs.llm_model_file)
        self.model_file.currentTextChanged.connect(self._model_changed)
        grid.addWidget(self.model_file, 1, 1)
        browse_model = QPushButton("Browse…")
        browse_model.clicked.connect(self.browse_model)
        grid.addWidget(browse_model, 1, 2)
        grid.addWidget(QLabel("llama-server.exe"), 2, 0)
        self.server_exe = QLineEdit(prefs.llm_server_exe)
        self.server_exe.textEdited.connect(self._changed)
        grid.addWidget(self.server_exe, 2, 1)
        browse_exe = QPushButton("Browse…")
        browse_exe.clicked.connect(self.browse_exe)
        grid.addWidget(browse_exe, 2, 2)
        grid.addWidget(QLabel("Server address"), 3, 0)
        self.server_url = QLineEdit(prefs.llm_server_url or "http://127.0.0.1:8080")
        self.server_url.textEdited.connect(self._changed)
        grid.addWidget(self.server_url, 3, 1, 1, 2)
        self.model_note = QLabel("")
        self.model_note.setWordWrap(True)
        grid.addWidget(self.model_note, 4, 1)
        self.download_button = QPushButton("Download…")
        self.download_button.setToolTip("Get llama.cpp and the models Historia was tested with")
        self.download_button.clicked.connect(self.open_download)
        grid.addWidget(self.download_button, 4, 2)
        self._start_widgets = (
            self.model_file,
            browse_model,
            self.server_exe,
            browse_exe,
            self.download_button,
        )
        v.addLayout(grid)

        row = QHBoxLayout()
        self.pilot = QCheckBox("Try three excerpts first (a pilot: its labels never count)")
        self.pilot.toggled.connect(self._changed)
        row.addWidget(self.pilot)
        row.addStretch()
        v.addLayout(row)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch()
        self.save_button = QPushButton("Save and check")
        self.save_button.clicked.connect(self.save)
        self.start_button = QPushButton("Start classification")
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self.start)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        for b in (self.save_button, self.start_button, cancel):
            row.addWidget(b)
        v.addLayout(row)
        self.find_installed()
        self._how_changed()

    # -- input ----------------------------------------------------------------------------

    def _how_changed(self, *_args: object) -> None:
        start = self.how.currentData() == START
        for w in self._start_widgets:
            w.setEnabled(start)
        self.server_url.setEnabled(not start)
        self._changed()

    def _changed(self, *_args: object) -> None:
        self.prepared = None
        self.start_button.setEnabled(False)

    def _model_changed(self, *_args: object) -> None:
        self.model_note.setText(model_note(self.model_file.currentText()))
        self._changed()

    def model_roots(self) -> list[Path]:
        prefs = self.services.settings.load()
        roots = list(self.services.model_roots())
        if prefs.llm_models_root:
            roots.insert(0, Path(prefs.llm_models_root))
        return roots

    def find_installed(self) -> model_catalog.Installed:
        """List installed models; fill in the model and the server if still empty (or
        gone), preferring the recommended model."""
        found = model_catalog.find_installed(self.model_roots())
        current = self.model_file.currentText().strip()  # adding items may change it
        for p in found.models:
            if self.model_file.findText(str(p)) < 0:
                self.model_file.addItem(str(p))
        self.model_file.setCurrentText(current)
        best = found.best_model()
        if best is not None and (not current or not Path(current).is_file()):
            self.model_file.setCurrentText(str(best))
        exe = self.server_exe.text().strip()
        if found.server_exe is not None and (not exe or not Path(exe).is_file()):
            self.server_exe.setText(str(found.server_exe))
        self._model_changed()
        return found

    def open_download(self) -> ModelDownloadDialog:
        dialog = ModelDownloadDialog(self.services, self.recording_active, self)
        dialog.installed.connect(lambda _root: self.find_installed())
        dialog.open()
        return dialog

    def browse_model(self) -> None:
        path = ui_ask_open_file(self.services, self, "Choose a model file", "Models (*.gguf)")
        if path:
            for other in models_near(path):
                if self.model_file.findText(other) < 0:
                    self.model_file.addItem(other)
            self.model_file.setCurrentText(path)

    def browse_exe(self) -> None:
        path = ui_ask_open_file(
            self.services, self, "Choose llama-server.exe", "llama-server (llama-server.exe)"
        )
        if path:
            self.server_exe.setText(path)
            self._changed()

    def _say(self, text: str, *, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setStyleSheet("color: #b00020;" if error else "")

    def _model_problem(self) -> str | None:
        """Why the chosen model cannot be used, checked without starting anything."""
        if self.how.currentData() == RUNNING:
            try:
                check_local(self.server_url.text())
            except ProviderError as e:
                return str(e)
            return None
        model, exe = self.model_file.currentText().strip(), self.server_exe.text().strip()
        if not model.lower().endswith(".gguf") or not Path(model).is_file():
            return "Choose a model file (.gguf) that exists."
        if not exe or not Path(exe).is_file():
            return "Choose llama-server.exe (from a llama.cpp release for Windows)."
        return None

    def save(self) -> bool:
        """Record roles and the model choice, then show the size of the work."""
        self._changed()
        roles = {
            p["discord_user_id"]: table.Role(c.currentData(), tuple(e.text().split(",")))
            for p, c, e in zip(self.people, self.role, self.characters, strict=True)
            if p.get("discord_user_id")
        }
        prefs = self.services.settings.load()
        start = self.how.currentData() == START
        prefs.llm_model_file = self.model_file.currentText().strip() if start else ""
        prefs.llm_server_exe = self.server_exe.text().strip()
        prefs.llm_server_url = "" if start else self.server_url.text().strip()
        self.services.settings.save(prefs)
        try:
            table.save_roles(self.chronicle, self.services.clock, roles, self.author)
            self.review.ensure_base(self.author)  # labels need lines that cannot move
            self.prepared = prepare(
                self.chronicle,
                self.review.vault,
                self.services.clock,
                LocalProvider.name,
                WindowParams(),
                glossary=self.glossary,
                author=self.author,
                off_machine=False,
            )
        except (table.TableError, ClassifyError, BaseError, ReviewError, OSError) as e:
            self._say(f"{e}", error=True)
            return False
        windows = self._windows()
        usage = estimate(self.prepared, windows)
        parts = len(windows) or len(self.prepared.windows)
        notes = [
            f"{len(self.prepared.lines)} line(s); {parts} of {len(self.prepared.windows)} "
            f"part(s), about {usage.output_tokens:,} tokens to generate. Nothing is sent."
        ]
        if not any(s.role == "gm" for s in self.prepared.seats):
            notes.append(
                "Nobody is marked as game master: descriptions and proposals will be harder "
                "to tell apart."
            )
        problem = self._model_problem()
        if problem:
            notes.append(problem)
        self._say("\n".join(notes), error=problem is not None)
        self.start_button.setEnabled(problem is None)
        return True

    def _windows(self) -> tuple[int, ...]:
        if self.prepared is None or not self.pilot.isChecked():
            return ()
        return pilot_windows(len(self.prepared.windows))

    def start(self) -> None:
        if self.prepared is None or self._model_problem():
            return
        if self.how.currentData() == RUNNING:
            args: tuple[str, ...] = ("--server-url", self.server_url.text().strip())
        else:
            args = (
                "--model-file",
                self.model_file.currentText().strip(),
                "--server-exe",
                self.server_exe.text().strip(),
            )
        self.choice = Choice(args, self._windows())
        self.accept()
