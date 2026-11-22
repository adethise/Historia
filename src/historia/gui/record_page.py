"""Record screen: pick server and channel, name the session, settle consent, record.

The banner is the single source of truth for the operator: it shows the engine's
state, never the GUI's assumptions. A green Discord connection is not shown as
"safe"; only CAPTURED is.
"""

from __future__ import annotations

from PySide6.QtCore import QDate, QLocale, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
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

from historia.capture.discord import JoinResult, VoiceChannel
from historia.core.models import ConsentState
from historia.core.state import SessionState
from historia.gui.discord_model import DiscordModel
from historia.gui.services import AppServices, ui_confirm, ui_notify
from historia.gui.tasks import run_async
from historia.recording.runner import SessionRunner
from historia.recording.session import RecordingSession, SessionError, SessionStatus
from historia.storage.chronicle import Chronicle

S = SessionState
BANNER = {
    # state: (background, text)
    S.DRAFT: ("#5f6368", "NOT RECORDING — choose a voice channel and join it"),
    S.CONNECTED: ("#b06000", "CONNECTED — NOT RECORDING. Every person needs a consent decision."),
    S.READY: ("#1a73e8", "READY — NOT RECORDING. Press Start recording when the group is ready."),
    S.RECORDING: ("#c5221f", "● RECORDING"),
    S.FINALIZING: ("#c5221f", "FINALIZING — saving the last audio, do not close"),
    S.CAPTURED: ("#188038", "CAPTURED — every track is saved and verified"),
    S.INTERRUPTED: ("#8b1a1a", "INTERRUPTED — recording ended unexpectedly; saved audio is safe"),
}
STALE_CHUNK_S = 45  # chunks are 30 s; older than this means writing has stalled


def default_session_title(date: QDate | None = None) -> str:
    """Today's date in the Windows display language, e.g. "Friday, November 20, 2026"
    or "vendredi 20 novembre 2026"."""
    return QLocale.system().toString(date or QDate.currentDate(), QLocale.FormatType.LongFormat)


def _hms(ns: int) -> str:
    s = max(0, ns) // 1_000_000_000
    return f"{s // 3600:d}:{s % 3600 // 60:02d}:{s % 60:02d}"


class RecordPage(QWidget):
    status_changed = Signal(object)  # SessionStatus, emitted from the engine thread
    session_finished = Signal()
    setup_requested = Signal()

    def __init__(
        self, services: AppServices, discord: DiscordModel, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.services = services
        self.discord = discord
        self.chronicle: Chronicle | None = None
        self.session: RecordingSession | None = None
        self.runner: SessionRunner | None = None
        self.status: SessionStatus | None = None
        self.channels: list[VoiceChannel] = []
        self._build()
        self.status_changed.connect(self._on_status)
        discord.connected.connect(self._on_discord_connected)
        discord.connect_failed.connect(self._on_discord_failed)
        discord.guilds_changed.connect(self.refresh_guilds)
        discord.lost.connect(
            lambda: self.discord_label.setText(
                "Discord connection lost. Reconnect before recording."
            )
        )
        self._render(None)

    # -- layout -------------------------------------------------------------------------

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        self.banner = QLabel()
        self.banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.banner.setWordWrap(True)
        font = QFont()
        font.setPointSize(15)
        font.setBold(True)
        self.banner.setFont(font)
        self.banner.setMinimumHeight(64)
        layout.addWidget(self.banner)
        self.subline = QLabel()
        self.subline.setWordWrap(True)
        layout.addWidget(self.subline)

        row = QHBoxLayout()
        self.discord_label = QLabel("Not connected to Discord.")
        self.connect_button = QPushButton("Connect to Discord")
        self.connect_button.clicked.connect(self.connect_discord)
        self.setup_button = QPushButton("Discord setup…")
        self.setup_button.clicked.connect(self.setup_requested.emit)
        row.addWidget(self.discord_label, 1)
        row.addWidget(self.connect_button)
        row.addWidget(self.setup_button)
        layout.addLayout(row)

        form = QFormLayout()
        self.guild_combo = QComboBox()
        self.guild_combo.currentIndexChanged.connect(self._guild_selected)
        self.channel_combo = QComboBox()
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Session name (today's date by default)")
        self._auto_title = ""
        form.addRow("Server", self.guild_combo)
        form.addRow("Voice channel", self.channel_combo)
        form.addRow("Session name", self.title_edit)
        layout.addLayout(form)

        actions = QHBoxLayout()
        self.join_button = QPushButton("Join channel (does not record)")
        self.join_button.clicked.connect(self.join)
        self.leave_button = QPushButton("Leave channel")
        self.leave_button.clicked.connect(self.leave)
        actions.addWidget(self.join_button)
        actions.addWidget(self.leave_button)
        actions.addStretch()
        layout.addLayout(actions)

        self.alert = QLabel()
        self.alert.setWordWrap(True)
        self.alert.setStyleSheet("color: #b06000; font-weight: bold;")
        layout.addWidget(self.alert)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["Participant", "In channel", "Consent", "Recording", "Health"]
        )
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3):  # in channel, consent buttons, recording: fit their content
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)

        controls = QHBoxLayout()
        self.start_button = QPushButton("Start recording")
        self.start_button.setStyleSheet("font-weight: bold; padding: 8px 18px;")
        self.start_button.clicked.connect(self.start)
        self.stop_button = QPushButton("Stop recording")
        self.stop_button.setStyleSheet("font-weight: bold; padding: 8px 18px;")
        self.stop_button.clicked.connect(self.stop)
        controls.addStretch()
        controls.addWidget(self.start_button)
        controls.addWidget(self.stop_button)
        layout.addLayout(controls)

    # -- Discord ----------------------------------------------------------------------------

    def set_chronicle(self, chronicle: Chronicle) -> None:
        self.chronicle = chronicle
        self.prefill_title()
        if not self.discord.is_connected and not self.discord.connecting:
            self.connect_discord()

    def prefill_title(self, *, force: bool = False) -> None:
        """Put today's date in the session name unless the operator typed their own."""
        current = self.title_edit.text().strip()
        if force or not current or current == self._auto_title:
            self._auto_title = default_session_title()
            self.title_edit.setText(self._auto_title)

    def connect_discord(self) -> None:
        if not self.discord.connect_stored():
            self.discord_label.setText("Discord is not set up yet.")
            self.setup_requested.emit()
            return
        self.discord_label.setText("Connecting to Discord…")
        self.connect_button.setEnabled(False)

    def _on_discord_connected(self, identity: object) -> None:
        self.connect_button.setEnabled(True)
        self.discord_label.setText(f"Discord: connected as {identity.username}")  # type: ignore[attr-defined]
        self.refresh_guilds()

    def _on_discord_failed(self, message: str) -> None:
        self.connect_button.setEnabled(True)
        self.discord_label.setText(f"Could not connect to Discord: {message}")

    def refresh_guilds(self) -> None:
        service = self.discord.service
        if service is None:
            return

        def show(guilds: list) -> None:
            settings = self.services.settings.load()
            current = self.guild_combo.currentData() or settings.last_guild_id
            self.guild_combo.blockSignals(True)
            self.guild_combo.clear()
            for g in guilds:
                self.guild_combo.addItem(g.name, g.id)
            index = max(0, self.guild_combo.findData(current))
            self.guild_combo.setCurrentIndex(index)
            self.guild_combo.blockSignals(False)
            self._guild_selected()
            if not guilds:
                self.discord_label.setText(
                    "The bot is not in any server yet. Use Discord setup… to invite it."
                )

        run_async(service.list_guilds, show, lambda e: self._on_discord_failed(str(e)), owner=self)

    def _guild_selected(self) -> None:
        service, guild_id = self.discord.service, self.guild_combo.currentData()
        if service is None or not guild_id:
            self.channel_combo.clear()
            return

        def show(channels: list[VoiceChannel]) -> None:
            self.channels = channels
            settings = self.services.settings.load()
            current = self.channel_combo.currentData() or settings.last_channel_id
            self.channel_combo.clear()
            model = self.channel_combo.model()
            for i, c in enumerate(channels):
                people = f" — {len(c.members)} here" if c.members else ""
                label = c.name + people + ("" if c.can_connect else " (no permission)")
                self.channel_combo.addItem(label, c.id)
                if not c.can_connect:
                    model.item(i).setEnabled(False)  # type: ignore[attr-defined]
            usable = [i for i, c in enumerate(channels) if c.can_connect]
            preferred = self.channel_combo.findData(current)
            index = preferred if preferred in usable else (usable[0] if usable else -1)
            self.channel_combo.setCurrentIndex(index)
            self._render(self.status)

        run_async(
            lambda: service.list_voice_channels(guild_id),
            show,
            lambda e: self._on_discord_failed(str(e)),
            owner=self,
        )

    # -- session lifecycle --------------------------------------------------------------------

    @property
    def active(self) -> bool:
        return self.session is not None

    def join(self) -> None:
        service = self.discord.service
        title = self.title_edit.text().strip()
        guild_id, channel_id = self.guild_combo.currentData(), self.channel_combo.currentData()
        if self.chronicle is None or service is None:
            return
        if not title:
            ui_notify(
                self.services,
                self,
                "Session name needed",
                "Give the session a name before joining.",
            )
            return
        if not channel_id:
            return
        settings = self.services.settings.load()
        settings.last_guild_id, settings.last_channel_id = guild_id, channel_id
        self.services.settings.save(settings)

        session = RecordingSession(
            self.chronicle, title, service, self.services.clock, capture_info=service.capture_info()
        )
        runner = SessionRunner(session)
        runner.listeners.append(self.status_changed.emit)
        service.bind_session(runner.post, session.origin_mono_ns)
        runner.start()
        self.session, self.runner = session, runner
        self.join_button.setEnabled(False)
        self.alert.setText("Joining the voice channel…")

        def joined(result: JoinResult) -> None:
            runner.call(
                session.connected,
                list(result.members),
                guild_id=result.guild_id,
                guild_name=result.guild_name,
                channel_id=result.channel_id,
                channel_name=result.channel_name,
            )
            self.alert.setText("")

        def failed(error: Exception) -> None:
            self.alert.setText(f"Could not join: {error}")
            self._teardown()

        run_async(lambda: service.join(guild_id, channel_id), joined, failed, owner=self)

    def set_consent(self, user_id: str, state: ConsentState) -> None:
        if self.runner is None or self.session is None:
            return
        try:
            self.runner.call(self.session.set_consent, user_id, state)
        except SessionError as e:
            ui_notify(self.services, self, "Consent", str(e))

    def start(self) -> None:
        if self.runner is None or self.session is None:
            return
        try:
            self.runner.call(self.session.start)
        except SessionError as e:
            ui_notify(self.services, self, "Cannot start", str(e))

    def stop(self) -> None:
        if self.runner is None or self.session is None:
            return
        if not ui_confirm(
            self.services, self, "Stop recording?", "Stop and save the recording now?"
        ):
            return
        self._finalize()

    def leave(self) -> None:
        if self.runner is None or self.session is None:
            return
        if self.session.state is S.RECORDING:
            self.stop()
            return
        self._finalize()

    def _finalize(self, on_done: object = None) -> None:
        runner, session = self.runner, self.session
        if runner is None or session is None:
            return
        self.stop_button.setEnabled(False)
        self.start_button.setEnabled(False)

        def done(_state: object) -> None:
            self._teardown()
            if callable(on_done):
                on_done()

        run_async(
            lambda: runner.call(session.stop, timeout=300),
            done,
            lambda e: (self.alert.setText(f"Stop failed: {e}"), self._teardown()),
        )

    def shutdown(self, on_done: object) -> None:
        """Window closing: finalize any active session, then call ``on_done``."""
        if not self.active:
            on_done()  # type: ignore[operator]
            return
        self._finalize(on_done)

    def _teardown(self) -> None:
        runner, session = self.runner, self.session
        self.runner, self.session = None, None
        if runner is not None:
            runner.stop()
        if self.discord.service is not None:
            self.discord.service.unbind_session()
        self.alert.setText("")
        if session is not None:
            final = session.status()
            session.close()
            self._render(final)
            if final.state in (S.CAPTURED, S.INTERRUPTED):
                self.prefill_title(force=True)  # the next session gets a fresh name
        self.join_button.setEnabled(True)
        self.session_finished.emit()

    # -- status -------------------------------------------------------------------------------

    def _on_status(self, status: SessionStatus) -> None:
        if self.session is None or status.session_id != self.session.id:
            return
        previous = self.status
        self._render(status)
        if previous and previous.state is S.RECORDING:
            known = {p.discord_user_id for p in previous.participants}
            for p in status.participants:
                if p.discord_user_id not in known and p.consent is ConsentState.PENDING:
                    self.alert.setText(
                        f"{p.display_name} joined and is NOT recorded. Ask them, "
                        "then press Consents if they agree."
                    )
        if status.state is S.INTERRUPTED and self.session is not None:
            self._teardown()

    def _render(self, status: SessionStatus | None) -> None:
        self.status = status
        state = status.state if status else S.DRAFT
        color, text = BANNER.get(state, ("#5f6368", state.value.upper()))
        sub = ""
        if status and state is S.RECORDING and status.recording_started_offset_ns is not None:
            text = f"● RECORDING  {_hms(status.offset_ns - status.recording_started_offset_ns)}"
            recording = [p for p in status.participants if p.recording]
            ages = [
                (status.offset_ns - p.last_chunk_offset_ns) / 1e9
                for p in recording
                if p.last_chunk_offset_ns is not None
            ]
            if recording and ages and max(ages) > STALE_CHUNK_S:
                color, sub = "#8b1a1a", "Audio writing has stalled — check the Health column."
            else:
                sub = f"Recording {len(recording)} participant(s). Audio is saved every 30 s."
        if status and state is S.INTERRUPTED:
            reason = (status.stop_reason or "unknown").replace("_", " ")
            sub = f"Reason: {reason}. Start a new session to continue recording."
        if status and state in (S.CAPTURED, S.INTERRUPTED):
            sub = (sub + " " if sub else "") + f"Saved in {status.session_dir}"
        if status and status.faults:
            sub += "  Faults: " + "; ".join(status.faults[-3:])
        self.banner.setText(text)
        self.banner.setStyleSheet(f"background:{color}; color:white; padding:10px;")
        self.subline.setText(sub)
        self._render_roster(status)

        live = self.session is not None
        self.join_button.setEnabled(
            not live and bool(self.channel_combo.currentData()) and self.discord.is_connected
        )
        self.leave_button.setEnabled(live and state in (S.CONNECTED, S.READY))
        self.start_button.setEnabled(live and bool(status and status.can_start))
        self.stop_button.setEnabled(live and state is S.RECORDING)
        for w in (self.guild_combo, self.channel_combo, self.title_edit):
            w.setEnabled(not live)

    def _render_roster(self, status: SessionStatus | None) -> None:
        participants = status.participants if status else []
        self.table.setRowCount(len(participants))
        recording_now = bool(status and status.state is S.RECORDING)
        live = (
            self.session is not None
            and status is not None
            and status.state in (S.CONNECTED, S.READY, S.RECORDING)
        )
        for row, p in enumerate(participants):
            self.table.setItem(
                row, 0, QTableWidgetItem(p.display_name + (" (bot)" if p.is_bot else ""))
            )
            ended = status is not None and status.state in (S.CAPTURED, S.INTERRUPTED, S.FINALIZING)
            here = "—" if ended else ("yes" if p.present else "left")
            self.table.setItem(row, 1, QTableWidgetItem(here))
            cell = QWidget()
            box = QHBoxLayout(cell)
            box.setContentsMargins(2, 0, 2, 0)
            box.addWidget(QLabel(p.consent.value))
            if live and not p.is_bot:
                yes = QPushButton("Consents")
                yes.setObjectName(f"consent-{p.discord_user_id}")
                yes.setEnabled(p.consent is not ConsentState.CONSENTED)
                yes.clicked.connect(
                    lambda _=False, u=p.discord_user_id: self.set_consent(u, ConsentState.CONSENTED)
                )
                no = QPushButton(
                    "Withdraw" if recording_now and p.consent.affirmative else "Exclude"
                )
                no.setObjectName(f"exclude-{p.discord_user_id}")
                no.setEnabled(p.consent not in (ConsentState.EXCLUDED, ConsentState.WITHDRAWN))
                no.clicked.connect(
                    lambda _=False, u=p.discord_user_id: self.set_consent(u, ConsentState.EXCLUDED)
                )
                box.addWidget(yes)
                box.addWidget(no)
            self.table.setCellWidget(row, 2, cell)
            self.table.setItem(row, 3, QTableWidgetItem("● recording" if p.recording else "no"))
            health = []
            if p.recording and p.last_chunk_offset_ns is not None and status is not None:
                health.append(
                    f"saved {(status.offset_ns - p.last_chunk_offset_ns) / 1e9:.0f} s ago"
                )
            elif p.recording:
                health.append("first save within 30 s")
            if p.decrypt_failures:
                health.append(f"{p.decrypt_failures} undecryptable packets")
            # Only consent-related drops are shown. A consenting person's audio
            # outside the recording (e.g. still talking as Stop is pressed) is
            # counted in the manifest but is not a problem to report.
            if p.dropped_packets and not p.recording:
                health.append("audio ignored (no consent)")
            self.table.setItem(row, 4, QTableWidgetItem(", ".join(health)))
        self.table.resizeRowsToContents()
