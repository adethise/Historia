"""The Historia main window."""

from __future__ import annotations

from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import QMainWindow, QStackedWidget, QTabWidget

from historia.gui.chronicle_page import ChroniclePage
from historia.gui.discord_model import DiscordModel
from historia.gui.discourse_page import DiscoursePage
from historia.gui.record_page import RecordPage
from historia.gui.review_page import ReviewPage
from historia.gui.services import AppServices, ui_ask_secret, ui_confirm, ui_notify
from historia.gui.sessions_page import SessionsPage
from historia.gui.wizard import SetupWizard
from historia.storage.chronicle import Chronicle


class MainWindow(QMainWindow):
    def __init__(self, services: AppServices | None = None) -> None:
        super().__init__()
        self.services = services or AppServices()
        self.discord = DiscordModel(self.services, self)
        self.chronicle: Chronicle | None = None
        self._closing = False
        self.setWindowTitle("Historia")
        self.resize(980, 720)

        self.stack = QStackedWidget()
        self.chronicle_page = ChroniclePage(self.services)
        self.tabs = QTabWidget()
        self.record_page = RecordPage(self.services, self.discord)
        self.sessions_page = SessionsPage(self.services)
        self.review_page = ReviewPage(self.services)
        self.discourse_page = DiscoursePage(self.services, self.review_page)
        self.tabs.addTab(self.record_page, "Record")
        self.tabs.addTab(self.sessions_page, "Sessions")
        self.tabs.addTab(self.review_page, "Review")
        self.tabs.addTab(self.discourse_page, "Discourse")
        self.stack.addWidget(self.chronicle_page)
        self.stack.addWidget(self.tabs)
        self.setCentralWidget(self.stack)

        self.chronicle_page.opened.connect(self.open_chronicle)
        self.record_page.setup_requested.connect(self.run_setup)
        self.record_page.session_finished.connect(self.sessions_page.refresh)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.sessions_page.review_requested.connect(self.review_session)
        self.sessions_page.manage_requested.connect(self._release_review)
        self.sessions_page.managed.connect(self.review_page.refresh_sessions)
        self._build_menu()
        self.statusBar().showMessage("Choose a Chronicle to begin.")

    def _tab_changed(self, _index: int) -> None:
        self.sessions_page.refresh()
        if self.tabs.currentWidget() is self.review_page:
            self.review_page.refresh_sessions()
        elif self.tabs.currentWidget() is self.discourse_page:
            self.review_page.refresh_sessions()
            self.discourse_page.refresh()

    def _release_review(self, session_id: str) -> None:
        review = self.review_page.review
        if review is not None and review.vault.id == session_id:
            self.review_page.close_review()
            self.discourse_page.refresh()

    def review_session(self, session_id: str) -> None:
        self.tabs.setCurrentWidget(self.review_page)
        self.review_page.open_session(session_id)

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        switch = QAction("Switch Chronicle…", self)
        switch.triggered.connect(self.switch_chronicle)
        quit_action = QAction("Quit", self)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(switch)
        file_menu.addSeparator()
        file_menu.addAction(quit_action)
        discord_menu = self.menuBar().addMenu("&Discord")
        setup = QAction("Discord setup…", self)
        setup.triggered.connect(self.run_setup)
        forget = QAction("Forget stored bot token", self)
        forget.triggered.connect(self.forget_token)
        discord_menu.addAction(setup)
        discord_menu.addAction(forget)
        models_menu = self.menuBar().addMenu("&Models")
        set_key = QAction("Set Anthropic API key…", self)
        set_key.triggered.connect(self.set_api_key)
        forget_key = QAction("Forget stored API key", self)
        forget_key.triggered.connect(self.forget_api_key)
        models_menu.addAction(set_key)
        models_menu.addAction(forget_key)

    def set_api_key(self) -> None:
        key = ui_ask_secret(
            self.services,
            self,
            "Anthropic API key",
            "Paste the key. It is stored in Windows Credential Manager, never in a file:",
        )
        if key and key.strip():
            self.services.set_api_key(key)
            self.statusBar().showMessage("API key saved to Windows Credential Manager.")

    def forget_api_key(self) -> None:
        if ui_confirm(
            self.services,
            self,
            "Forget API key",
            "Remove the Anthropic API key from Windows Credential Manager?",
        ):
            self.services.clear_api_key()

    def open_chronicle(self, chronicle: Chronicle) -> None:
        if self.record_page.active or self.discourse_page.busy:
            return
        self.chronicle = chronicle
        self.setWindowTitle(f"Historia — {chronicle.name}")
        self.statusBar().showMessage(f"Chronicle: {chronicle.name}   ({chronicle.root})")
        self.stack.setCurrentWidget(self.tabs)
        self.record_page.set_chronicle(chronicle)
        self.sessions_page.set_chronicle(chronicle)
        self._open_glossary(chronicle)  # first: the review's name cards need it
        self.review_page.set_chronicle(chronicle)
        self.discourse_page.set_chronicle(chronicle)
        pending = self.sessions_page.needs_recovery()
        if pending and ui_confirm(
            self.services,
            self,
            "Unfinished sessions",
            f"{len(pending)} session(s) in this Chronicle were left unfinished, probably by a "
            "crash. Recover them now? Saved audio is verified and kept; nothing is deleted.",
        ):
            self.sessions_page.recover()

    def _open_glossary(self, chronicle: Chronicle) -> None:
        """Reconcile the Chronicle's glossary with the per-user copy (ADR 0010)."""
        from historia.review.glossary import GlossaryError, open_glossary

        try:
            glossary, report = open_glossary(
                chronicle, self.services.clock, self.services.glossary_mirror_root
            )
        except (GlossaryError, OSError) as e:
            self.review_page.set_glossary(None)
            self.statusBar().showMessage(f"Glossary unavailable: {e}")
            return
        self.review_page.set_glossary(glossary)
        message = report.message()
        if message:
            self.statusBar().showMessage(message)
            ui_notify(self.services, self, "Glossary", message)

    def switch_chronicle(self) -> None:
        if self.record_page.active:
            return
        if self.discourse_page.busy:
            self.statusBar().showMessage("Wait for the classification to finish first.")
            return
        self.review_page.close_review()
        self.chronicle_page.refresh_recent()
        self.stack.setCurrentWidget(self.chronicle_page)

    def run_setup(self) -> SetupWizard:
        wizard = SetupWizard(self.discord, self)
        wizard.finished.connect(lambda _: self.record_page.refresh_guilds())
        wizard.open()
        return wizard

    def forget_token(self) -> None:
        if self.record_page.active:
            return
        if ui_confirm(
            self.services,
            self,
            "Forget token",
            "Remove the bot token from Windows Credential Manager?",
        ):
            self.services.clear_token()
            self.discord.close()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API
        if self._closing:
            event.accept()
            return
        if self.record_page.active:
            recording = (
                self.record_page.status is not None
                and self.record_page.status.state.value == "recording"
            )
            question = (
                "A recording is in progress. Stop it, save everything, and quit?"
                if recording
                else "Leave the voice channel and quit?"
            )
            if not ui_confirm(self.services, self, "Quit Historia", question):
                event.ignore()
                return
            event.ignore()
            self.record_page.shutdown(self._finish_close)
            return
        if self.sessions_page.busy and not ui_confirm(
            self.services,
            self,
            "Quit Historia",
            "A transcription is running. Stop it and quit? Recordings are untouched and the "
            "transcription can be run again later.",
        ):
            event.ignore()
            return
        if self.discourse_page.busy and not ui_confirm(
            self.services,
            self,
            "Quit Historia",
            "A classification is running. Stop it and quit? Finished parts are kept and it "
            "can be completed later.",
        ):
            event.ignore()
            return
        self._finish_close()
        event.accept()

    def _finish_close(self) -> None:
        self.discourse_page.stop_classification()
        self.review_page.close_review()
        self.sessions_page.stop_transcription()
        self.discord.close()
        if not self._closing:
            self._closing = True
            self.close()
