"""Capture port: what any Discord capture adapter delivers and accepts.

Times are session offsets in nanoseconds (the adapter converts its own clock using
the measured clock offset, ADR 0004). User IDs are Discord snowflakes as strings.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Member:
    user_id: str
    display_name: str
    is_bot: bool = False


@dataclass(frozen=True)
class MemberJoined:
    member: Member
    at_ns: int


@dataclass(frozen=True)
class MemberLeft:
    user_id: str
    at_ns: int


@dataclass(frozen=True)
class OpusPacket:
    user_id: str
    ssrc: int
    seq: int
    rtp_ts: int
    at_ns: int  # arrival time
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class DecryptFailed:
    user_id: str
    at_ns: int
    detail: str = ""


@dataclass(frozen=True)
class ConnectionLost:
    at_ns: int
    detail: str = ""


@dataclass(frozen=True)
class CaptureCrashed:
    at_ns: int
    detail: str = ""


CaptureEvent = (
    MemberJoined | MemberLeft | OpusPacket | DecryptFailed | ConnectionLost | CaptureCrashed
)


class CaptureControl(Protocol):
    """Commands the session engine sends to the capture adapter.

    ``subscribe`` is the adapter-side consent gate: an adapter must not forward
    audio for a user who is not subscribed.
    """

    def subscribe(self, user_id: str) -> None: ...

    def unsubscribe(self, user_id: str) -> None: ...

    def disconnect(self) -> None: ...
