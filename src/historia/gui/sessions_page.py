"""Sessions in the Chronicle: state, transcription (as a separate process), files."""

from __future__ import annotations

import re
import time
from pathlib import Path

from PySide6.QtCore import QProcess, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from historia.core.clock import SystemClock
from historia.gui.services import AppServices, ui_confirm, ui_notify
from historia.gui.tasks import run_async
from historia.recording.recovery import recover_all, sessions_needing_recovery
from historia.redaction import redact
from historia.storage.chronicle import Chronicle, SessionSummary
from historia.transcription.run import format_duration

TRANSCRIBABLE = {"captured", "interrupted", "transcription_failed", "transcribing", "transcribed"}
MODELS = ["auto", "large-v3", "large-v3-turbo", "medium", "small", "base", "tiny"]
DEVICES = [("NVIDIA GPU", "auto"), ("CPU (very slow)", "cpu")]
# Lines printed by `historia transcribe` (cli.ProgressPrinter / cmd_transcribe).
PROGRESS_RE = re.compile(r"progress:\s*([0-9.]+)%")
SESSION_RE = re.compile(r"session:\s*(\d+)/(\d+)\s*(.*)")


class SessionsPage(QWidget):
    #: The operator asked to review a session (session id).
    review_requested = Signal(str)
    #: About to export/delete a session (id): its review must be closed first.
    manage_requested = Signal(str)
    #: The Manage dialog closed (files may have changed).
    managed = Signal()

    def __init__(self, services: AppServices, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        self.chronicle: Chronicle | None = None
        self.sessions: list[SessionSummary] = []
        self.process: QProcess | None = None
        self.queue: list[str] = []
        self._partial, self._error = "", ""
        self._started = time.monotonic()
        self._session_n, self._session_total = 1, 1
        self._loading_prefs = False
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
        row.addWidget(QLabel("Device"))
        self.device_combo = QComboBox()
        for label, value in DEVICES:
            self.device_combo.addItem(label, value)
        row.addWidget(self.device_combo)
        row.addWidget(QLabel("Language"))
        self.language = QLineEdit()
        self.language.setPlaceholderText("auto (or en, fr, …)")
        self.language.setMaximumWidth(140)
        row.addWidget(self.language)
        self.compare_check = QCheckBox("Glossary comparison run (experimental)")
        self.compare_check.setToolTip(
            "Transcribe again with the glossary names as hints, as an extra run. The "
            "transcript is not replaced; the Review tab shows where the two runs differ."
        )
        row.addWidget(self.compare_check)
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
            ("Review selected", self.review_selected),
            ("Manage…", self.manage_selected),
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
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setFormat("%p%")
        self.progress.setVisible(False)
        layout.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setPlaceholderText(
            "Transcription runs locally in a separate process. "
            "Closing it never affects the recordings."
        )
        layout.addWidget(self.log)
        self.model_combo.currentTextChanged.connect(self._save_prefs)
        self.device_combo.currentIndexChanged.connect(self._device_changed)
        self.language.editingFinished.connect(self._save_prefs)

    def set_chronicle(self, chronicle: Chronicle) -> None:
        self.chronicle = chronicle
        prefs = self.services.settings.load()
        self._loading_prefs = True
        self.model_combo.setCurrentText(prefs.stt_model if prefs.stt_model in MODELS else "auto")
        self.device_combo.setCurrentIndex(max(0, self.device_combo.findData(prefs.stt_device)))
        self.language.setText(prefs.stt_language)
        self._loading_prefs = False
        self.refresh()

    def _save_prefs(self) -> None:
        if self._loading_prefs:
            return
        s = self.services.settings.load()
        s.stt_model, s.stt_language = self.model_combo.currentText(), self.language.text().strip()
        s.stt_device = self.device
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

    def transcribe_command(self, session_ids: str | list[str]) -> list[str]:
        assert self.chronicle is not None
        ids = [session_ids] if isinstance(session_ids, str) else session_ids
        cmd = self.services.worker_command() + [
            "transcribe",
            "--chronicle",
            str(self.chronicle.root),
        ]
        for sid in ids:
            cmd += ["--session", sid]
        cmd += ["--model", self.model_combo.currentText(), "--device", self.device]
        if self.language.text().strip():
            cmd += ["--language", self.language.text().strip()]
        if self.compare_check.isChecked():
            cmd.append("--glossary-hotwords")
        return cmd

    @property
    def device(self) -> str:
        return self.device_combo.currentData() or "auto"

    def _device_changed(self) -> None:
        if (
            self.device == "cpu"
            and not self._loading_prefs
            and not ui_confirm(
                self.services,
                self,
                "Transcribe on the CPU?",
                "Transcription on the CPU is very slow: a multi-hour session can take many "
                "hours, even days with large models. Use it only without an NVIDIA GPU, "
                "preferably with the small or base model. Switch to CPU?",
            )
        ):
            self.device_combo.setCurrentIndex(0)
            return
        self._save_prefs()

    def transcribe_selected(self) -> None:
        s = self.selected()
        if s is None:
            return
        if self.compare_check.isChecked() and s.state != "transcribed":
            ui_notify(
                self.services,
                self,
                "Not ready",
                "A comparison run needs a transcribed session.",
            )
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
        """Start one worker for everything queued, so the model loads only once."""
        if not self.queue:
            self.transcribe_button.setEnabled(True)
            self.transcribe_all_button.setEnabled(True)
            return
        batch, self.queue = self.queue, []
        cmd = self.transcribe_command(batch)
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(
            lambda: self._output(bytes(proc.readAllStandardOutput()).decode("utf-8", "replace"))
        )
        proc.finished.connect(lambda code, _status: self._finished(code))
        self.process = proc
        self._partial, self._error, self._session_n, self._session_total = "", "", 1, len(batch)
        self._started = time.monotonic()
        self.transcribe_button.setEnabled(False)
        self.transcribe_all_button.setEnabled(False)
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self._status(f"Starting transcription of {len(batch)} session(s)…")
        self.log.appendPlainText(f"— starting transcription of {len(batch)} session(s)")
        proc.start(cmd[0], cmd[1:])
        self.refresh()

    def _status(self, text: str, color: str = "") -> None:
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {color}; font-weight: bold;" if color else "")

    def _output(self, chunk: str) -> None:
        self._partial += redact(chunk).replace("\r\n", "\n").replace("\r", "\n")
        *lines, self._partial = self._partial.split("\n")
        for line in lines:
            self._line(line.rstrip())

    def _line(self, line: str) -> None:
        if not line:
            return
        if line.startswith("progress:"):
            m = PROGRESS_RE.match(line)
            if m:
                fraction = float(m.group(1)) / 100
                overall = (self._session_n - 1 + fraction) / max(1, self._session_total)
                self.progress.setValue(int(overall * 1000))
                detail = line.split("|", 1)[1].strip() if "|" in line else ""
                self._status(
                    f"Session {self._session_n}/{self._session_total}: {fraction:.0%}   {detail}"
                )
            return
        self.log.appendPlainText(line)
        if line.startswith("session:"):
            m = SESSION_RE.match(line)
            if m:
                self._session_n, self._session_total = int(m.group(1)), int(m.group(2))
                self.progress.setValue(int((self._session_n - 1) / self._session_total * 1000))
                self._status(f"Session {self._session_n}/{self._session_total}: {m.group(3)}")
        elif line.startswith("stage:"):
            self._status(
                f"Session {self._session_n}/{self._session_total}: "
                f"{line.removeprefix('stage:').strip()}"
            )
        elif line.startswith("ERROR:"):
            self._error = line.removeprefix("ERROR:").strip()
            self._status("Transcription stopped: see the message below.", "#c5221f")
        elif line.startswith("WARNING:"):
            self._status(line, "#b06000")

    def _finished(self, code: int) -> None:
        if self._partial:
            self._line(self._partial)
            self._partial = ""
        took = format_duration(time.monotonic() - self._started)
        sessions = f"{self._session_total} session" + ("s" if self._session_total != 1 else "")
        self.log.appendPlainText(f"— finished after {took} (exit code {code})")
        self.process = None
        if code == 0:
            self.progress.setValue(1000)
            self._status(f"Transcription finished in {took} ({sessions}).", "#188038")
        elif self._error:
            self._status(f"Transcription stopped after {took}.", "#c5221f")
            ui_notify(self.services, self, "Transcription could not run", self._error)
        else:
            self._status(
                f"Transcription ended with errors after {took} (exit code {code}); "
                "recordings are untouched and it can be run again.",
                "#c5221f",
            )
        self.refresh()
        self._next()

    def stop_transcription(self) -> None:
        self.queue.clear()
        if self.process is not None:
            self.process.kill()
            self.process.waitForFinished(5000)

    # -- files and recovery ---------------------------------------------------------------------

    def manage_selected(self):
        """Export or delete the selected session's files, after a preview."""
        s = self.selected()
        if s is None or self.chronicle is None:
            self._status("Select a session first.")
            return None
        if self.busy:
            self._status("Wait for the transcription to finish first.")
            return None
        from historia.gui.manage_dialog import ManageDialog

        self.manage_requested.emit(s.id)
        dialog = ManageDialog(self.services, self.chronicle, s.id, self)
        dialog.finished.connect(lambda _r: (self.refresh(), self.managed.emit()))
        dialog.show()
        self._manage_dialog = dialog
        return dialog

    def review_selected(self) -> None:
        s = self.selected()
        if s is None:
            self._status("Select a session first.")
            return
        self.review_requested.emit(s.id)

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
