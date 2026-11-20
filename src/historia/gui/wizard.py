"""First-run Discord setup: create a bot, check its token, invite it to a server."""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWizard,
    QWizardPage,
)

from historia.capture.discord import BotIdentity
from historia.gui.discord_model import DiscordModel
from historia.gui.tasks import run_async

PORTAL = "https://discord.com/developers/applications"


def _text(html: str) -> QLabel:
    label = QLabel(html)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setOpenExternalLinks(True)
    return label


class IntroPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Connect Historia to Discord")
        layout = QVBoxLayout(self)
        layout.addWidget(
            _text(
                "Historia joins your voice channel through <b>your own Discord bot</b>. "
                "Discord only lets a bot see servers it has been invited to, so each group "
                "makes one once. It takes about three minutes:"
                "<ol><li>Create an application and its bot in the Discord Developer Portal.</li>"
                "<li>Paste the bot's token here (it is stored in Windows Credential Manager, "
                "never in a file).</li>"
                "<li>Invite the bot to your game server.</li></ol>"
                "The bot never records anyone until you start a session and every person "
                "present has a consent decision."
            )
        )
        button = QPushButton("Open the Discord Developer Portal")
        button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(PORTAL)))
        layout.addWidget(button)
        layout.addStretch()


class TokenPage(QWizardPage):
    def __init__(self, model: DiscordModel) -> None:
        super().__init__()
        self.model = model
        self.identity: BotIdentity | None = None
        self.setTitle("Create the bot and paste its token")
        layout = QVBoxLayout(self)
        layout.addWidget(
            _text(
                "In the Developer Portal:<ol>"
                "<li><b>New Application</b> → name it (for example <i>Historia</i>) → Create.</li>"
                "<li>Open the <b>Bot</b> tab → <b>Reset Token</b> → <b>Copy</b>.</li>"
                "<li>No privileged intents are needed; leave them off.</li></ol>"
                "Treat the token like a password: anyone with it controls the bot."
            )
        )
        row = QHBoxLayout()
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("Bot token")
        self.check = QPushButton("Check token")
        self.check.clicked.connect(self.verify)
        row.addWidget(self.token)
        row.addWidget(self.check)
        layout.addLayout(row)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()
        self.token.textChanged.connect(self._edited)

    def _edited(self) -> None:
        self.identity = None
        self.status.setText("")
        self.completeChanged.emit()

    def verify(self) -> None:
        token = self.token.text().strip()
        if not token:
            self.status.setText("Paste the bot token first.")
            return
        self.check.setEnabled(False)
        self.status.setText("Checking with Discord…")

        def ok(identity: BotIdentity) -> None:
            self.model.services.set_token(token)
            self.identity = identity
            self.check.setEnabled(True)
            self.status.setText(
                f"✔ Connected as <b>{identity.username}</b>. "
                "Token saved to Windows Credential Manager."
            )
            self.completeChanged.emit()

        def bad(error: Exception) -> None:
            self.check.setEnabled(True)
            code = getattr(error, "code", "")
            hint = (
                (
                    "Discord rejected this token. Copy it again from the Bot tab "
                    "(Reset Token gives a new one)."
                )
                if code == "auth_failed"
                else str(error)
            )
            self.status.setText(f"✘ {hint}")

        self.model.connect_with(token, ok, bad)

    def isComplete(self) -> bool:  # noqa: N802 - Qt API
        return self.identity is not None


class InvitePage(QWizardPage):
    def __init__(self, model: DiscordModel) -> None:
        super().__init__()
        self.model = model
        self.setTitle("Invite the bot to your game server")
        layout = QVBoxLayout(self)
        layout.addWidget(
            _text(
                "Open the invite link, pick your game server, and authorize. Historia asks "
                "only for <b>View Channel</b> and <b>Connect</b>. You need the "
                "<i>Manage Server</i> permission on that server (ask its owner otherwise)."
            )
        )
        self.link = QLineEdit()
        self.link.setReadOnly(True)
        layout.addWidget(self.link)
        row = QHBoxLayout()
        open_button = QPushButton("Open invite link")
        open_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.link.text())))
        copy_button = QPushButton("Copy")
        copy_button.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.link.text()))
        row.addWidget(open_button)
        row.addWidget(copy_button)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(QLabel("Servers the bot is in (updates automatically):"))
        self.servers = QListWidget()
        layout.addWidget(self.servers)
        model.guilds_changed.connect(self.refresh)

    def initializePage(self) -> None:  # noqa: N802 - Qt API
        if self.model.identity:
            self.link.setText(self.model.identity.invite_url)
        self.refresh()

    def refresh(self) -> None:
        service = self.model.service
        if service is None:
            return

        def show(guilds: list) -> None:
            self.servers.clear()
            self.servers.addItems([g.name for g in guilds])
            self.completeChanged.emit()

        run_async(service.list_guilds, show, lambda e: None, owner=self)

    def isComplete(self) -> bool:  # noqa: N802 - Qt API
        return self.servers.count() > 0


class SetupWizard(QWizard):
    def __init__(self, model: DiscordModel, parent: object = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.setWindowTitle("Discord setup")
        self.token_page = TokenPage(model)
        self.invite_page = InvitePage(model)
        self.addPage(IntroPage())
        self.addPage(self.token_page)
        self.addPage(self.invite_page)
        self.resize(640, 480)
