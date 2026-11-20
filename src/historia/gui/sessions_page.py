"""Sessions in the Chronicle: state, transcription (as a separate process), files."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QProcess, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from historia.core.clock import SystemClock
from historia.gui.services import AppServices, ui_notify
from historia.gui.tasks import run_async
from historia.recording.recovery import recover_all, sessions_needing_recovery
from historia.redaction import redact
from historia.storage.chronicle import Chronicle, SessionSummary

TRANSCRIBABLE = {"captured", "interrupted", "transcription_failed", "transcribing", "transcribed"}
MODELS = ["auto", "large-v3", "medium", "small", "base", "tiny"]


class SessionsPage(QWidget):
    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        self.chronicle: Chronicle | None = None
        self.sessions: list[SessionSummary] = []
        self.process: QProcess | None = None
        self.queue: list[str] = []
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Session", "Created (UTC)", "State", "Transcript"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        row.addWidget(QLabel("Model"))
        self.model_combo = QComboBox()
        self.model_combo.addItems(MODELS)
        row.addWidget(self.model_combo)
        row.addWidget(QLabel("Language"))
        self.language = QLineEdit()
        self.language.setPlaceholderText("auto (or en, fr, …)")
        self.language.setMaximumWidth(140)
        row.addWidget(self.language)
        self.transcribe_button = QPushButton("Transcribe selected")
        self.transcribe_button.clicked.connect(self.transcribe_selected)
        self.transcribe_all_button = QPushButton("Transcribe all waiting")
        self.transcribe_all_button.clicked.connect(self.transcribe_waiting)
        row.addWidget(self.transcribe_button)
        row.addWidget(self.transcribe_all_button)
        row.addStretch()
        layout.addLayout(row)

        files = QHBoxLayout()
        for label, slot in (
            ("Open transcript", self.open_transcript),
            ("Open session folder", self.open_folder),
            ("Recover unfinished sessions", self.recover),
            ("Refresh", self.refresh),
        ):
            b = QPushButton(label)
            b.clicked.connect(slot)
            files.addWidget(b)
        files.addStretch()
        layout.addLayout(files)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setPlaceholderText(
            "Transcription runs locally in a separate process. "
            "Closing it never affects the recordings."
        )
        layout.addWidget(self.log)
        self.model_combo.currentTextChanged.connect(self._save_prefs)
        self.language.editingFinished.connect(self._save_prefs)

    def set_chronicle(self, chronicle: Chronicle) -> None:
        self.chronicle = chronicle
        prefs = self.services.settings.load()
        self.model_combo.setCurrentText(prefs.stt_model if prefs.stt_model in MODELS else "auto")
        self.language.setText(prefs.stt_language)
        self.refresh()

    def _save_prefs(self) -> None:
        s = self.services.settings.load()
        s.stt_model, s.stt_language = self.model_combo.currentText(), self.language.text().strip()
        self.services.settings.save(s)

    def refresh(self) -> None:
        if self.chronicle is None:
            return
        self.sessions = list(reversed(self.chronicle.list_sessions()))
        self.table.setRowCount(len(self.sessions))
        for row, s in enumerate(self.sessions):
            has_md = (s.path / "transcript" / "transcript.md").is_file()
            for col, text in enumerate(
                (
                    s.title or s.id,
                    s.created_utc[:19].replace("T", " "),
                    s.state.replace("_", " "),
                    "yes" if has_md else "",
                )
            ):
                self.table.setItem(row, col, QTableWidgetItem(text))

    def selected(self) -> SessionSummary | None:
        rows = {i.row() for i in self.table.selectedIndexes()}
        return self.sessions[min(rows)] if rows else None

    # -- transcription ------------------------------------------------------------------------

    def transcribe_command(self, session_id: str) -> list[str]:
        assert self.chronicle is not None
        cmd = self.services.worker_command() + [
            "transcribe",
            "--chronicle",
            str(self.chronicle.root),
            "--session",
            session_id,
            "--model",
            self.model_combo.currentText(),
        ]
        if self.language.text().strip():
            cmd += ["--language", self.language.text().strip()]
        return cmd

    def transcribe_selected(self) -> None:
        s = self.selected()
        if s is None:
            return
        if s.state not in TRANSCRIBABLE:
            ui_notify(
                self.services,
                self,
                "Not ready",
                f"This session is {s.state}; only finished recordings can be transcribed.",
            )
            return
        self._enqueue([s.id])

    def transcribe_waiting(self) -> None:
        waiting = [s.id for s in self.sessions if s.state in TRANSCRIBABLE - {"transcribed"}]
        if not waiting:
            ui_notify(self.services, self, "Nothing to do", "No sessions are waiting.")
            return
        self._enqueue(waiting)

    def _enqueue(self, ids: list[str]) -> None:
        self.queue.extend(i for i in ids if i not in self.queue)
        if self.process is None:
            self._next()

    @property
    def busy(self) -> bool:
        return self.process is not None

    def _next(self) -> None:
        if not self.queue:
            self.transcribe_button.setEnabled(True)
            self.transcribe_all_button.setEnabled(True)
            return
        session_id = self.queue.pop(0)
        cmd = self.transcribe_command(session_id)
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(
            lambda: self.log.appendPlainText(
                redact(bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")).rstrip()
            )
        )
        proc.finished.connect(lambda code, _status: self._finished(code))
        self.process = proc
        self.transcribe_button.setEnabled(False)
        self.transcribe_all_button.setEnabled(False)
        self.log.appendPlainText(f"— starting transcription of {session_id}")
        proc.start(cmd[0], cmd[1:])
        self.refresh()

    def _finished(self, code: int) -> None:
        self.log.appendPlainText(f"— finished (exit code {code})")
        self.process = None
        self.refresh()
        self._next()

    def stop_transcription(self) -> None:
        self.queue.clear()
        if self.process is not None:
            self.process.kill()
            self.process.waitForFinished(5000)

    # -- files and recovery ---------------------------------------------------------------------

    def open_transcript(self) -> None:
        s = self.selected()
        if s is None:
            return
        md = s.path / "transcript" / "transcript.md"
        if not md.is_file():
            ui_notify(self.services, self, "No transcript yet", "Transcribe the session first.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(md)))

    def open_folder(self) -> None:
        s = self.selected()
        target = s.path if s else (self.chronicle.root if self.chronicle else None)
        if target:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(target))))

    def recover(self, on_done: object = None) -> None:
        if self.chronicle is None:
            return
        chronicle = self.chronicle

        def report(reports: list) -> None:
            lines = []
            for r in reports:
                title = r.title or r.session_id[:8]
                if r.skipped:
                    lines.append(f"{title}: skipped ({r.skipped})")
                else:
                    lines.append(
                        f"{title}: {r.previous_state} → {r.new_state}; "
                        f"{r.verified} chunk(s) verified, {len(r.salvaged)} salvaged "
                        f"({r.recovered_samples / 48_000:.1f} s), "
                        f"{len(r.failed)} checksum failure(s)"
                    )
            ui_notify(
                self.services, self, "Recovery", "\n".join(lines) or "No sessions needed recovery."
            )
            self.refresh()
            if callable(on_done):
                on_done()

        run_async(
            lambda: recover_all(chronicle, SystemClock()),
            report,
            lambda e: ui_notify(self.services, self, "Recovery failed", str(e)),
            owner=self,
        )

    def needs_recovery(self) -> list[SessionSummary]:
        return sessions_needing_recovery(self.chronicle) if self.chronicle else []
