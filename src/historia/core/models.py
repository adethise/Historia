"""Provider-independent records (docs/architecture.md, "Core records").

Offsets are integer nanoseconds from the session's monotonic origin (the moment the
session was created). Audio positions are also kept in 48 kHz samples, Discord's
Opus clock, so chunk boundaries are exact. Intervals are half-open ``[start, end)``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

SAMPLE_RATE = 48_000
NS_PER_S = 1_000_000_000


def samples_to_ns(samples: int) -> int:
    return samples * NS_PER_S // SAMPLE_RATE


def ns_to_samples(ns: int) -> int:
    return round(ns * SAMPLE_RATE / NS_PER_S)


class ConsentState(StrEnum):
    PENDING = "pending"
    CONSENTED = "consented"
    EXCLUDED = "excluded"
    WITHDRAWN = "withdrawn"

    @property
    def resolved(self) -> bool:
        return self is not ConsentState.PENDING

    @property
    def affirmative(self) -> bool:
        return self is ConsentState.CONSENTED


class StopReason(StrEnum):
    OPERATOR = "operator"
    SHUTDOWN = "shutdown"
    BOT_DISCONNECT = "bot_disconnect"
    CAPTURE_CRASH = "capture_crash"
    WRITE_FAULT = "write_fault"
    APP_CRASH = "app_crash"  # set by startup recovery for a session left mid-capture

    @property
    def expected(self) -> bool:
        """An expected stop can end Captured; an unexpected one always ends Interrupted
        (vision.md acceptance scenario 5)."""
        return self in (StopReason.OPERATOR, StopReason.SHUTDOWN)


class TrackCloseReason(StrEnum):
    PARTICIPANT_LEFT = "participant_left"
    CONSENT_WITHDRAWN = "consent_withdrawn"
    SESSION_STOPPED = "session_stopped"
    WRITE_FAULT = "write_fault"
    RECOVERED = "recovered"  # the process died with the track open


class ChunkStatus(StrEnum):
    COMMITTED = "committed"
    RECOVERED = "recovered"  # salvaged from a partial file after a crash


@dataclass
class Record:
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Participant(Record):
    id: str
    discord_user_id: str
    display_name: str  # snapshot at first sight; later names go to the audit log


@dataclass
class ConsentChange(Record):
    participant_id: str
    state: ConsentState
    offset_ns: int
    utc: str
    recorded_by: str  # "operator" in Phase 1: the operator attests the decision
    note: str = ""


@dataclass
class ParticipationInterval(Record):
    id: str
    participant_id: str
    joined_offset_ns: int
    left_offset_ns: int | None = None
    connection_instance: int = 1  # 1 for first join, 2 after first reconnect, ...


@dataclass
class ChunkRecord(Record):
    id: str
    track_id: str
    seq: int
    path: str  # relative to the session directory, forward slashes
    start_sample: int
    sample_count: int
    start_offset_ns: int
    duration_ns: int
    byte_length: int
    sha256: str
    packet_count: int
    silence_frames: int
    codec: str = "opus"
    container: str = "ogg"
    sample_rate: int = SAMPLE_RATE
    channels: int = 2
    status: ChunkStatus = ChunkStatus.COMMITTED
    committed_utc: str = ""
    #: True when recovery inferred the start from the previous chunk's end.
    start_inferred: bool = False


@dataclass
class TrackRecord(Record):
    id: str
    participant_id: str
    participation_interval_id: str
    start_sample: int
    start_offset_ns: int
    opened_utc: str
    end_sample: int | None = None
    end_offset_ns: int | None = None
    close_reason: TrackCloseReason | None = None
    stats: dict[str, int] = field(default_factory=dict)
