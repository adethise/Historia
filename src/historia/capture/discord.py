"""Discord capture adapter: the app-facing side of the Node sidecar (ADR 0003).

One ``DiscordService`` lives for the whole application: it logs in, lists servers
and voice channels for the GUI, joins a channel, and, while a session is bound,
translates sidecar events into capture-port events with session offsets. It also
implements ``CaptureControl`` (subscribe / unsubscribe / disconnect).
"""

from __future__ import annotations

import base64
import binascii
import logging
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from historia.capture.port import (
    CaptureCrashed,
    CaptureEvent,
    ConnectionLost,
    DecryptFailed,
    Member,
    MemberJoined,
    MemberLeft,
    OpusPacket,
)
from historia.capture.sidecar import ClockSync, SidecarError, SidecarProcess
from historia.redaction import redact

log = logging.getLogger(__name__)

SIDECAR_DIR = Path(__file__).resolve().parents[3] / "sidecar"


def default_sidecar_command() -> list[str]:
    node = shutil.which("node")
    if node is None:
        raise SidecarError("node_missing", "Node.js is not installed or not on PATH")
    main = SIDECAR_DIR / "src" / "main.mjs"
    if not (SIDECAR_DIR / "node_modules").is_dir():
        raise SidecarError("sidecar_not_installed", f"run: npm ci --prefix {SIDECAR_DIR}")
    return [node, str(main)]


@dataclass(frozen=True)
class BotIdentity:
    id: str
    username: str
    application_id: str
    invite_url: str
    versions: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Guild:
    id: str
    name: str


@dataclass(frozen=True)
class VoiceChannel:
    id: str
    name: str
    can_connect: bool
    members: tuple[Member, ...]


@dataclass(frozen=True)
class JoinResult:
    guild_id: str
    guild_name: str
    channel_id: str
    channel_name: str
    members: tuple[Member, ...]


def _member(d: dict[str, Any]) -> Member:
    return Member(
        str(d["user_id"]), str(d.get("display_name") or d["user_id"]), bool(d.get("is_bot"))
    )


EventSink = Callable[[CaptureEvent], None]


class DiscordService:
    def __init__(self, command: list[str] | None = None, cwd: str | None = None):
        self._command = command
        self._cwd = cwd
        self._sidecar: SidecarProcess | None = None
        self._lock = threading.Lock()
        self._sink: EventSink | None = None
        self._origin_mono = 0
        self.identity: BotIdentity | None = None
        self.clock: ClockSync | None = None
        self.joined: JoinResult | None = None
        self.on_guilds_changed: Callable[[], None] | None = None
        self.on_unexpected_exit: Callable[[], None] | None = None
        self.unmapped_packets = 0

    # -- lifecycle ------------------------------------------------------------------

    def connect(self, token: str) -> BotIdentity:
        if self._sidecar is not None and self._sidecar.running:
            raise SidecarError("already_connected")
        sidecar = SidecarProcess(
            self._command or default_sidecar_command(), self._on_event, cwd=self._cwd
        )
        sidecar.start()
        self._sidecar = sidecar
        try:
            ready = sidecar.request("hello", timeout=45.0, token=token)
            self.clock = sidecar.measure_clock()
        except Exception:
            sidecar.close()
            self._sidecar = None
            raise
        bot = ready["bot"]
        self.identity = BotIdentity(
            id=str(bot["id"]),
            username=str(bot.get("username", "")),
            application_id=str(ready.get("application_id", bot["id"])),
            invite_url=str(ready.get("invite_url", "")),
            versions=dict(ready.get("versions", {})),
        )
        log.info("logged in to Discord as bot %s", self.identity.username)
        return self.identity

    @property
    def connected(self) -> bool:
        return self._sidecar is not None and self._sidecar.running

    def close(self) -> None:
        sidecar, self._sidecar = self._sidecar, None
        if sidecar is not None:
            sidecar.close()
        self.joined = None

    def _require(self) -> SidecarProcess:
        if self._sidecar is None or not self._sidecar.running:
            raise SidecarError("not_connected", "not connected to Discord")
        return self._sidecar

    # -- browsing ------------------------------------------------------------------------

    def list_guilds(self) -> list[Guild]:
        reply = self._require().request("list_guilds")
        return sorted(
            (Guild(str(g["id"]), str(g["name"])) for g in reply["guilds"]),
            key=lambda g: g.name.lower(),
        )

    def list_voice_channels(self, guild_id: str) -> list[VoiceChannel]:
        reply = self._require().request("list_channels", guild_id=guild_id)
        return [
            VoiceChannel(
                str(c["id"]),
                str(c["name"]),
                bool(c["can_connect"]),
                tuple(_member(m) for m in c.get("members", [])),
            )
            for c in reply["channels"]
        ]

    # -- voice ----------------------------------------------------------------------------

    def join(self, guild_id: str, channel_id: str) -> JoinResult:
        reply = self._require().request(
            "join", timeout=40.0, guild_id=guild_id, channel_id=channel_id
        )
        if reply["type"] == "join_failed":
            raise SidecarError("join_failed", str(reply.get("reason", "")))
        self.joined = JoinResult(
            guild_id=str(reply["guild_id"]),
            guild_name=str(reply.get("guild_name", "")),
            channel_id=str(reply["channel_id"]),
            channel_name=str(reply.get("channel_name", "")),
            members=tuple(_member(m) for m in reply.get("members", [])),
        )
        return self.joined

    def bind_session(self, sink: EventSink, origin_mono_ns: int) -> None:
        """Route voice events to ``sink`` with offsets relative to ``origin_mono_ns``."""
        with self._lock:
            self._sink = sink
            self._origin_mono = origin_mono_ns

    def unbind_session(self) -> None:
        with self._lock:
            self._sink = None

    def capture_info(self) -> dict[str, Any]:
        return {
            "adapter": "node-sidecar",
            "versions": dict(self.identity.versions) if self.identity else {},
            "clock_offset_ns": self.clock.offset_ns if self.clock else None,
            "clock_rtt_ns": self.clock.rtt_ns if self.clock else None,
        }

    # CaptureControl -----------------------------------------------------------------

    def subscribe(self, user_id: str) -> None:
        self._require().request("subscribe", user_id=user_id, timeout=5.0)

    def unsubscribe(self, user_id: str) -> None:
        self._require().request("unsubscribe", user_id=user_id, timeout=5.0)

    def disconnect(self) -> None:
        self.joined = None
        if self._sidecar is not None and self._sidecar.running:
            self._sidecar.request("leave", timeout=10.0)

    # -- events ---------------------------------------------------------------------------

    def _offset(self, msg: dict[str, Any]) -> int:
        assert self.clock is not None
        return self.clock.to_local(int(msg["t_ns"])) - self._origin_mono

    def _on_event(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "guilds_changed":
            if self.on_guilds_changed:
                self.on_guilds_changed()
            return
        if kind == "unmapped":
            self.unmapped_packets += 1
            return
        if kind == "process_exit":
            if not msg.get("expected"):
                self._emit(
                    CaptureCrashed(self._now_offset(), f"sidecar exited ({msg.get('returncode')})")
                )
                if self.on_unexpected_exit:
                    self.on_unexpected_exit()
            return
        if kind == "fatal":
            log.error("sidecar reported a fatal error: %s", redact(str(msg.get("message", ""))))
            return
        event = self._translate(kind, msg)
        if event is not None:
            self._emit(event)

    def _now_offset(self) -> int:
        return time.perf_counter_ns() - self._origin_mono

    def _translate(self, kind: str | None, msg: dict[str, Any]) -> CaptureEvent | None:
        if self.clock is None:
            return None
        if kind == "opus":
            try:
                data = base64.b64decode(msg["data"], validate=True)
            except (binascii.Error, KeyError):
                return None
            return OpusPacket(
                str(msg["user_id"]),
                int(msg["ssrc"]),
                int(msg["seq"]),
                int(msg["rtp"]),
                self._offset(msg),
                data,
            )
        if kind == "member_joined":
            return MemberJoined(_member(msg), self._offset(msg))
        if kind == "member_left":
            return MemberLeft(str(msg["user_id"]), self._offset(msg))
        if kind == "decrypt_failed":
            return DecryptFailed(str(msg["user_id"]), self._offset(msg), str(msg.get("reason", "")))
        if kind == "connection_lost":
            self.joined = None
            return ConnectionLost(self._offset(msg), str(msg.get("detail", "")))
        return None

    def _emit(self, event: CaptureEvent) -> None:
        with self._lock:
            sink = self._sink
        if sink is not None:
            sink(event)
