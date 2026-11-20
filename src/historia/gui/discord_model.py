"""Shared Discord connection for the window (wizard + record screen)."""

from __future__ import annotations

from collections.abc import Callable

import shiboken6
from PySide6.QtCore import QObject, Signal

from historia.capture.discord import BotIdentity, DiscordService
from historia.capture.sidecar import SidecarError
from historia.gui.services import AppServices
from historia.gui.tasks import run_async


class DiscordModel(QObject):
    connected = Signal(object)  # BotIdentity
    connect_failed = Signal(str)
    guilds_changed = Signal()
    lost = Signal()

    def __init__(self, services: AppServices, parent: QObject | None = None):
        super().__init__(parent)
        self.services = services
        self.service: DiscordService | None = None
        self.identity: BotIdentity | None = None
        self.connecting = False
        self._generation = 0

    @property
    def is_connected(self) -> bool:
        return self.service is not None and self.service.connected

    def connect_with(
        self,
        token: str,
        on_done: Callable[[BotIdentity], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        """Log in with ``token`` (replacing any current connection)."""
        if self.connecting:
            return
        self.close()  # resets ``connecting``; set it after
        self.connecting = True
        self._generation += 1
        generation = self._generation
        service = self.services.discord_factory()
        service.on_guilds_changed = self._emit_later(self.guilds_changed)
        service.on_unexpected_exit = self._emit_later(self.lost)

        def login() -> BotIdentity:
            identity = service.connect(token)
            if self._generation != generation or not shiboken6.isValid(self):
                service.close()  # the window closed or reconnected meanwhile
                raise SidecarError("superseded")
            return identity

        def done(identity: BotIdentity) -> None:
            self.connecting = False
            self.service, self.identity = service, identity
            self.connected.emit(identity)
            if on_done:
                on_done(identity)

        def failed(error: Exception) -> None:
            if getattr(error, "code", "") == "superseded":
                return
            self.connecting = False
            self.connect_failed.emit(str(error))
            if on_error:
                on_error(error)

        run_async(login, done, failed, owner=self)

    def _emit_later(self, signal: Signal) -> Callable[[], None]:  # type: ignore[valid-type]
        """A callback for the sidecar's reader thread that is safe after the window is gone."""

        def emit() -> None:
            if shiboken6.isValid(self):
                signal.emit()  # type: ignore[attr-defined]

        return emit

    def connect_stored(self) -> bool:
        """Connect with the token in Credential Manager. False if there is none."""
        token = self.services.get_token()
        if not token:
            return False
        self.connect_with(token)
        return True

    def close(self) -> None:
        self._generation += 1  # any login still in flight will shut itself down
        self.connecting = False
        service, self.service, self.identity = self.service, None, None
        if service is not None:
            service.close()
