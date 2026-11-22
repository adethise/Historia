"""The recording session engine.

Single-threaded and event-driven: a runtime (capture supervisor, GUI, or CLI) feeds it
capture events and periodic ``tick`` calls from one thread. It owns the consent gate,
track lifecycle, and finalization, and writes every transition to ``audit.jsonl``.

Invariants enforced here:

- Nothing is subscribed or written for a participant without affirmative consent.
- Packets that arrive anyway are dropped, counted, and audited (never stored).
- A late joiner starts PENDING and unrecorded; recording continues for others.
- Withdrawal closes the participant's track immediately.
- Each join is a new participation interval; each recording stretch is a new track.
- An unexpected end (bot disconnect, capture crash, write fault) finalizes as
  INTERRUPTED; CAPTURED requires an expected stop and every chunk verified on disk.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from historia.capture.opus import InvalidOpusPacket
from historia.capture.port import (
    CaptureControl,
    CaptureCrashed,
    CaptureEvent,
    ConnectionLost,
    DecryptFailed,
    Member,
    MemberJoined,
    MemberLeft,
    OpusPacket,
)
from historia.capture.track_recorder import TrackRecorder, WriteFault
from historia.core.clock import Clock, iso_utc
from historia.core.consent import ConsentRoster, RosterEntry
from historia.core.ids import new_id
from historia.core.models import (
    SAMPLE_RATE,
    ChunkRecord,
    ConsentChange,
    ConsentState,
    Participant,
    ParticipationInterval,
    StopReason,
    TrackCloseReason,
    TrackRecord,
    ns_to_samples,
    samples_to_ns,
)
from historia.core.state import CAPTURE_TERMINAL, SessionState, check_transition
from historia.recording.sink import VaultTrackSink
from historia.storage.chronicle import Chronicle
from historia.storage.lock import SessionLock

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
OPERATOR = "operator"


class SessionError(Exception):
    pass


@dataclass
class _OpenTrack:
    record: TrackRecord
    recorder: TrackRecorder
    entry: RosterEntry
    last_commit_offset_ns: int | None = None
    decrypt_failures: int = 0


@dataclass
class ParticipantStatus:
    participant_id: str
    discord_user_id: str
    display_name: str
    consent: ConsentState
    present: bool
    recording: bool
    is_bot: bool
    last_chunk_offset_ns: int | None
    decrypt_failures: int
    # Packets from someone whose consent is not affirmative (pending, excluded,
    # withdrawn): dropped because of consent.
    dropped_packets: int
    # Packets from a consenting person while no track of theirs was open (before
    # Start, after Stop, between leaving and rejoining): dropped because nothing
    # was being recorded, not because of consent.
    ignored_packets: int = 0


@dataclass
class SessionStatus:
    session_id: str
    title: str
    state: SessionState
    offset_ns: int
    can_start: bool
    participants: list[ParticipantStatus] = field(default_factory=list)
    faults: list[str] = field(default_factory=list)
    recording_started_offset_ns: int | None = None
    stop_reason: str | None = None
    session_dir: str = ""


class RecordingSession:
    def __init__(
        self,
        chronicle: Chronicle,
        title: str,
        control: CaptureControl,
        clock: Clock,
        *,
        chunk_seconds: int = 30,
        jitter_lag_ms: int = 1000,
        capture_info: dict[str, Any] | None = None,
        continues_session_id: str | None = None,
    ):
        title = title.strip()
        if not title:
            raise SessionError("a session needs a name")
        self.id = new_id()
        self.title = title
        self.chronicle = chronicle
        self._control = control
        self._clock = clock
        self._chunk_samples = chunk_seconds * SAMPLE_RATE
        self._chunk_seconds = chunk_seconds
        self._lag_ns = jitter_lag_ms * 1_000_000
        self._capture_info = capture_info or {}
        self._continues = continues_session_id

        self.state = SessionState.DRAFT
        self._origin_mono = clock.mono_ns()
        self._created_utc = iso_utc(clock.utc_now())
        self._discord: dict[str, Any] = {}
        self._recording_started: tuple[int, str] | None = None
        self._stopped: tuple[int, str] | None = None
        self._stop_reason: StopReason | None = None
        self._integrity: dict[str, Any] = {}

        self.roster = ConsentRoster()
        self._bots: set[str] = set()
        self._intervals: dict[str, list[ParticipationInterval]] = {}
        self._tracks: list[TrackRecord] = []
        self._open: dict[str, _OpenTrack] = {}  # by discord user id
        self._dropped: Counter[str] = Counter()
        self._drop_audited: set[str] = set()
        self._ignored: Counter[str] = Counter()
        self._ignore_audited: set[tuple[str, SessionState]] = set()
        self._decrypt_failures: Counter[str] = Counter()
        self._faults: list[str] = []

        self.vault = chronicle.create_session_vault(self.id)
        # Held until capture is final; tells recovery this session is live.
        self._lock = SessionLock(self.vault.root)
        self._lock.acquire()
        self._audit("session_created", title=title, continues_session_id=continues_session_id)
        self._write_manifest()

    # -- time -----------------------------------------------------------------------

    def offset_now(self) -> int:
        return self._clock.mono_ns() - self._origin_mono

    @property
    def origin_mono_ns(self) -> int:
        """Monotonic time of offset 0; capture adapters convert arrival times with it."""
        return self._origin_mono

    def _utc(self) -> str:
        return iso_utc(self._clock.utc_now())

    # -- audit and manifest --------------------------------------------------------------

    def _audit(self, event: str, *, offset_ns: int | None = None, **fields: Any) -> None:
        record = {
            "event": event,
            "utc": self._utc(),
            "offset_ns": self.offset_now() if offset_ns is None else offset_ns,
            "session_id": self.id,
            **{k: v for k, v in fields.items() if v is not None},
        }
        self.vault.audit(record)
        log.info("session %s: %s", self.id, event)

    def _set_state(self, target: SessionState, **fields: Any) -> None:
        check_transition(self.state, target)
        previous = self.state
        self.state = target
        self._audit("state_changed", **{"from": previous.value, "to": target.value}, **fields)
        self._write_manifest()

    def manifest(self, *, include_chunks: bool = False) -> dict[str, Any]:
        participants = []
        for e in self.roster.entries():
            p = e.participant
            participants.append(
                {
                    **p.to_dict(),
                    "is_bot": p.discord_user_id in self._bots,
                    "consent": e.consent.value,
                    "consent_history": [c.to_dict() for c in e.history],
                    "intervals": [i.to_dict() for i in self._intervals.get(p.id, [])],
                    "dropped_unconsented_packets": self._dropped[p.discord_user_id],
                    "ignored_outside_recording_packets": self._ignored[p.discord_user_id],
                    "decrypt_failures": self._decrypt_failures[p.discord_user_id],
                }
            )
        tracks = []
        for t in self._tracks:
            item = t.to_dict()
            if include_chunks:
                item["chunks"] = self.vault.read_chunks(t.participant_id, t.id).records
            tracks.append(item)
        started = self._recording_started
        stopped = self._stopped
        return {
            "schema_version": SCHEMA_VERSION,
            "id": self.id,
            "chronicle_id": self.chronicle.id,
            "title": self.title,
            "state": self.state.value,
            "created_utc": self._created_utc,
            "continues_session_id": self._continues,
            "clock": {
                "monotonic_source": "perf_counter_ns",
                "origin": "session created",
                "sample_rate": SAMPLE_RATE,
            },
            "recording_started_offset_ns": started[0] if started else None,
            "recording_started_utc": started[1] if started else None,
            "stopped_offset_ns": stopped[0] if stopped else None,
            "stopped_utc": stopped[1] if stopped else None,
            "stop_reason": self._stop_reason.value if self._stop_reason else None,
            "discord": self._discord,
            "capture": self._capture_info,
            "chunk_seconds": self._chunk_seconds,
            "participants": participants,
            "tracks": tracks,
            "integrity": self._integrity,
            "faults": self._faults,
        }

    def _write_manifest(self, *, include_chunks: bool = False) -> None:
        self.vault.write_manifest(self.manifest(include_chunks=include_chunks))

    # -- roster -------------------------------------------------------------------------

    def _ensure_participant(self, member: Member) -> RosterEntry:
        entry = self.roster.get(member.user_id)
        if entry is None:
            entry = self.roster.add(Participant(new_id(), member.user_id, member.display_name))
            self._audit(
                "participant_added",
                participant_id=entry.participant.id,
                discord_user_id=member.user_id,
                display_name=member.display_name,
                is_bot=member.is_bot,
            )
            if member.is_bot:
                self._bots.add(member.user_id)
                self._change_consent(entry, ConsentState.EXCLUDED, "system", "bot account")
        elif member.display_name != entry.participant.display_name:
            self._audit(
                "display_name_seen",
                participant_id=entry.participant.id,
                display_name=member.display_name,
            )
        return entry

    def _join(self, member: Member, at_ns: int) -> RosterEntry:
        entry = self._ensure_participant(member)
        if entry.present:
            return entry
        intervals = self._intervals.setdefault(entry.participant.id, [])
        interval = ParticipationInterval(
            new_id(), entry.participant.id, at_ns, connection_instance=len(intervals) + 1
        )
        intervals.append(interval)
        entry.present = True
        self._audit(
            "member_joined",
            offset_ns=at_ns,
            participant_id=entry.participant.id,
            interval_id=interval.id,
            connection_instance=interval.connection_instance,
            consent=entry.consent.value,
        )
        return entry

    def _change_consent(
        self, entry: RosterEntry, state: ConsentState, recorded_by: str, note: str = ""
    ) -> None:
        change = ConsentChange(
            entry.participant.id, state, self.offset_now(), self._utc(), recorded_by, note
        )
        previous = entry.consent
        self.roster.record(change, entry.participant.discord_user_id)
        self._drop_audited.discard(entry.participant.discord_user_id)
        self._audit(
            "consent_changed",
            participant_id=entry.participant.id,
            **{"from": previous.value, "to": state.value},
            recorded_by=recorded_by,
            note=note or None,
        )

    def _update_readiness(self) -> None:
        if self.state is SessionState.CONNECTED and self.roster.resolved():
            self._set_state(SessionState.READY)
        elif self.state is SessionState.READY and not self.roster.resolved():
            self._set_state(SessionState.CONNECTED, reason="roster unresolved")

    @property
    def can_start(self) -> bool:
        return self.state is SessionState.READY

    # -- operator actions ------------------------------------------------------------------

    def connected(
        self,
        members: list[Member],
        *,
        guild_id: str = "",
        guild_name: str = "",
        channel_id: str = "",
        channel_name: str = "",
    ) -> None:
        """The capture adapter joined the voice channel (not recording)."""
        self._discord = {
            "guild_id": guild_id,
            "guild_name": guild_name,
            "channel_id": channel_id,
            "channel_name": channel_name,
        }
        self._set_state(SessionState.CONNECTED)
        now = self.offset_now()
        for m in members:
            self._join(m, now)
        self._update_readiness()
        self._write_manifest()

    def set_consent(self, discord_user_id: str, state: ConsentState, note: str = "") -> None:
        if self.state in CAPTURE_TERMINAL or self.state is SessionState.FINALIZING:
            raise SessionError(f"consent cannot change in state {self.state}")
        if state is ConsentState.PENDING:
            raise SessionError("a decision cannot be reset to pending")
        entry = self.roster.entry(discord_user_id)
        if discord_user_id in self._bots and state is ConsentState.CONSENTED:
            raise SessionError("bot accounts are not recorded")
        recording = self.state is SessionState.RECORDING
        if recording and entry.consent is ConsentState.CONSENTED and state is ConsentState.EXCLUDED:
            state = ConsentState.WITHDRAWN  # once recorded, a refusal is a withdrawal
        if state is entry.consent:
            return
        if not recording and state is ConsentState.WITHDRAWN:
            state = ConsentState.EXCLUDED  # nothing recorded yet: plain exclusion
        self._change_consent(entry, state, OPERATOR, note)
        if recording:
            if state.affirmative:
                self._open_track(entry)
            else:
                self._close_track(discord_user_id, TrackCloseReason.CONSENT_WITHDRAWN)
        self._update_readiness()
        self._write_manifest()

    def start(self) -> None:
        if not self.can_start:
            raise SessionError("cannot start: every participant needs a consent decision")
        self._recording_started = (self.offset_now(), self._utc())
        self._set_state(SessionState.RECORDING)
        for entry in self.roster.present():
            if self.roster.may_record(entry.participant.discord_user_id):
                self._open_track(entry)
        self._write_manifest()

    def stop(self, reason: StopReason = StopReason.OPERATOR) -> SessionState:
        """Finalize. Returns the terminal capture state reached."""
        if self.state in (SessionState.CONNECTED, SessionState.READY):
            self._control.disconnect()
            self._set_state(SessionState.DRAFT, reason=reason.value)
            return self.state
        if self.state is not SessionState.RECORDING:
            return self.state
        # Every I/O step below is attempted even if an earlier one failed; failures
        # are recorded and force INTERRUPTED. Recovery resolves whatever disk state
        # remains if even the final manifest cannot be written.
        self._stop_reason = reason
        self._stopped = (self.offset_now(), self._utc())
        check_transition(self.state, SessionState.FINALIZING)
        self.state = SessionState.FINALIZING
        self._try(
            "audit",
            lambda: self._audit(
                "state_changed", **{"from": "recording", "to": "finalizing"}, reason=reason.value
            ),
        )
        self._try("manifest", self._write_manifest)
        close_reason = (
            TrackCloseReason.WRITE_FAULT
            if reason is StopReason.WRITE_FAULT
            else TrackCloseReason.SESSION_STOPPED
        )
        clean = True
        for user_id in list(self._open):
            clean = self._close_track(user_id, close_reason, finalizing=True) and clean
        for entry in self.roster.present():
            self._close_interval(entry, self._stopped[0])
        self._try("disconnect", self._control.disconnect)
        verified, failed = self._verify_chunks()
        self._integrity = {"verified_chunks": verified, "failed_chunks": failed}
        captured = reason.expected and clean and not failed and not self._faults
        target = SessionState.CAPTURED if captured else SessionState.INTERRUPTED
        check_transition(self.state, target)
        self.state = target
        if not self._try("manifest", lambda: self._write_manifest(include_chunks=True)):
            self.state = SessionState.INTERRUPTED  # an undurable manifest is not Captured
            self._try("manifest", lambda: self._write_manifest(include_chunks=True))
        self._try(
            "audit",
            lambda: self._audit(
                "session_finalized",
                state=self.state.value,
                stop_reason=reason.value,
                verified_chunks=verified,
                failed_chunks=len(failed),
            ),
        )
        self._lock.release()
        return self.state

    def close(self) -> None:
        """Release the session lock. A session still recording is finalized first."""
        if self.state is SessionState.RECORDING:
            self.stop(StopReason.SHUTDOWN)
        self._lock.release()

    def _try(self, label: str, fn: Callable[[], object]) -> bool:
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - finalization must continue
            self._faults.append(f"{label} failed: {type(e).__name__}: {e}")
            log.error("session %s: %s failed", self.id, label)
            return False
        return True

    # -- capture events -----------------------------------------------------------------------

    def handle(self, event: CaptureEvent) -> None:
        try:
            self._dispatch(event)
        except (WriteFault, OSError) as e:
            self._write_fault(f"{type(e).__name__}: {e}")

    def _dispatch(self, event: CaptureEvent) -> None:
        match event:
            case OpusPacket():
                self._on_packet(event)
            case MemberJoined(member=member, at_ns=at_ns):
                if self.state in CAPTURE_TERMINAL or self.state is SessionState.DRAFT:
                    return
                entry = self._join(member, at_ns)
                if self.state is SessionState.RECORDING:
                    if self.roster.may_record(member.user_id):
                        self._open_track(entry)
                    elif not entry.consent.resolved:
                        self._audit("late_joiner_pending", participant_id=entry.participant.id)
                self._update_readiness()
                self._write_manifest()
            case MemberLeft(user_id=user_id, at_ns=at_ns):
                entry = self.roster.get(user_id)
                if entry is None or not entry.present:
                    return
                self._close_track(user_id, TrackCloseReason.PARTICIPANT_LEFT)
                self._close_interval(entry, at_ns)
                self._audit("member_left", offset_ns=at_ns, participant_id=entry.participant.id)
                self._update_readiness()
                self._write_manifest()
            case DecryptFailed(user_id=user_id, detail=detail):
                self._decrypt_failures[user_id] += 1
                open_track = self._open.get(user_id)
                if open_track is not None:
                    open_track.decrypt_failures += 1
                if self._decrypt_failures[user_id] == 1:
                    entry = self.roster.get(user_id)
                    self._audit(
                        "decrypt_failed",
                        participant_id=entry.participant.id if entry else None,
                        discord_user_id=user_id,
                        detail=detail or None,
                    )
            case ConnectionLost(detail=detail):
                self._audit("connection_lost", detail=detail or None)
                self.stop(StopReason.BOT_DISCONNECT)
            case CaptureCrashed(detail=detail):
                self._faults.append(f"capture crashed: {detail}")
                self._audit("capture_crashed", detail=detail or None)
                self.stop(StopReason.CAPTURE_CRASH)

    def _on_packet(self, p: OpusPacket) -> None:
        track = self._open.get(p.user_id)
        if track is None or self.state is not SessionState.RECORDING:
            entry = self.roster.get(p.user_id)
            if entry is not None and entry.consent.affirmative:
                self._ignore_outside_recording(p.user_id, entry)
                return
            self._dropped[p.user_id] += 1
            if p.user_id not in self._drop_audited:
                self._drop_audited.add(p.user_id)
                self._audit(
                    "unconsented_audio_dropped",
                    participant_id=entry.participant.id if entry else None,
                    discord_user_id=p.user_id,
                )
            return
        try:
            track.recorder.push(p.ssrc, p.seq, p.rtp_ts, ns_to_samples(p.at_ns), p.data)
        except InvalidOpusPacket:
            track.recorder.timeline.stats["invalid_packets"] += 1

    def _ignore_outside_recording(self, user_id: str, entry: RosterEntry) -> None:
        """A consenting person's audio while none of their tracks is open.

        Typical cases: talking just after Stop (packets still in flight), before
        Start, or between leaving and rejoining. Not a consent event. Once capture
        is final the audit log is closed, so it is only counted for the window.
        """
        self._ignored[user_id] += 1
        if self.state in CAPTURE_TERMINAL:
            return
        key = (user_id, self.state)
        if key not in self._ignore_audited:
            self._ignore_audited.add(key)
            self._audit(
                "audio_ignored_outside_recording",
                participant_id=entry.participant.id,
                discord_user_id=user_id,
                session_state=self.state.value,
            )

    def tick(self) -> None:
        """Advance silent tracks so chunks keep rolling; call about once a second."""
        if self.state is not SessionState.RECORDING:
            return
        horizon = ns_to_samples(self.offset_now() - self._lag_ns)
        try:
            for track in list(self._open.values()):
                track.recorder.advance_to(horizon)
        except (WriteFault, OSError) as e:
            self._write_fault(f"{type(e).__name__}: {e}")

    def shutdown(self) -> SessionState:
        """Application is closing: finalize whatever is in progress."""
        return self.stop(StopReason.SHUTDOWN)

    # -- tracks -----------------------------------------------------------------------------

    def _open_track(self, entry: RosterEntry) -> None:
        user_id = entry.participant.discord_user_id
        if user_id in self._open or not self.roster.may_record(user_id):
            return
        interval = self._intervals[entry.participant.id][-1]
        now = self.offset_now()
        start_sample = ns_to_samples(now)
        record = TrackRecord(
            id=new_id(),
            participant_id=entry.participant.id,
            participation_interval_id=interval.id,
            start_sample=start_sample,
            start_offset_ns=samples_to_ns(start_sample),
            opened_utc=self._utc(),
        )
        self.vault.create_track(entry.participant.id, record.id, record.to_dict())
        sink = VaultTrackSink(
            self.vault,
            entry.participant.id,
            record.id,
            self._clock,
            on_commit=lambda chunk, uid=user_id: self._chunk_committed(uid, chunk),
        )
        recorder = TrackRecorder(sink, start_sample, chunk_samples=self._chunk_samples)
        self._tracks.append(record)
        self._open[user_id] = _OpenTrack(record, recorder, entry)
        if not self._try("subscribe", lambda: self._control.subscribe(user_id)):
            # The track stays open (it records silence) and the fault is visible in
            # status; the operator decides whether to stop.
            self._try(
                "audit",
                lambda: self._audit("subscribe_failed", participant_id=entry.participant.id),
            )
        self._audit(
            "track_opened",
            participant_id=entry.participant.id,
            track_id=record.id,
            interval_id=interval.id,
            start_offset_ns=record.start_offset_ns,
        )

    def _chunk_committed(self, user_id: str, chunk: ChunkRecord) -> None:
        track = self._open.get(user_id)
        if track is not None:
            track.last_commit_offset_ns = self.offset_now()

    def _close_track(
        self, user_id: str, reason: TrackCloseReason, *, finalizing: bool = False
    ) -> bool:
        """Close and commit a track. Returns False if its last chunk failed to commit."""
        track = self._open.pop(user_id, None)
        if track is None:
            return True
        # The local gate (no open track -> packets dropped) holds even if this fails.
        self._try("unsubscribe", lambda: self._control.unsubscribe(user_id))
        ok = True
        try:
            track.recorder.close()
        except WriteFault as e:
            ok = False
            self._faults.append(f"write fault closing track {track.record.id}: {e}")
        rec = track.record
        rec.end_sample = track.recorder.position
        rec.end_offset_ns = samples_to_ns(rec.end_sample)
        rec.close_reason = TrackCloseReason.WRITE_FAULT if not ok else reason
        rec.stats = dict(track.recorder.timeline.stats) | {
            "decrypt_failures": track.decrypt_failures,
            "chunks": track.recorder.chunks_committed,
        }
        ok = (
            self._try(
                "track metadata",
                lambda: self.vault.write_track_meta(rec.participant_id, rec.id, rec.to_dict()),
            )
            and ok
        )
        self._try(
            "audit",
            lambda: self._audit(
                "track_closed",
                participant_id=rec.participant_id,
                track_id=rec.id,
                reason=rec.close_reason.value,
                end_offset_ns=rec.end_offset_ns,
                chunks=track.recorder.chunks_committed,
            ),
        )
        if not ok and not finalizing:
            self._write_fault("track close failed")
        return ok

    def _close_interval(self, entry: RosterEntry, at_ns: int) -> None:
        intervals = self._intervals.get(entry.participant.id)
        if intervals and intervals[-1].left_offset_ns is None:
            intervals[-1].left_offset_ns = at_ns
        entry.present = False

    def _verify_chunks(self) -> tuple[int, list[str]]:
        verified, failed = 0, []
        for t in self._tracks:
            try:
                records = self.vault.read_chunks(t.participant_id, t.id).records
            except OSError as e:
                failed.append(f"{t.id}: chunk index unreadable ({e})")
                continue
            for rec in records:
                try:
                    good = self.vault.verify_chunk(rec)
                except OSError:
                    good = False
                if good:
                    verified += 1
                else:
                    failed.append(rec["path"])
        return verified, failed

    def _write_fault(self, detail: str) -> None:
        self._faults.append(f"write fault: {detail}")
        log.error("session %s: write fault", self.id)
        self._try("audit", lambda: self._audit("write_fault", detail=detail))
        if self.state is SessionState.RECORDING:
            self.stop(StopReason.WRITE_FAULT)

    # -- observation --------------------------------------------------------------------------

    def status(self) -> SessionStatus:
        participants = []
        for e in self.roster.entries():
            uid = e.participant.discord_user_id
            open_track = self._open.get(uid)
            participants.append(
                ParticipantStatus(
                    participant_id=e.participant.id,
                    discord_user_id=uid,
                    display_name=e.participant.display_name,
                    consent=e.consent,
                    present=e.present,
                    recording=open_track is not None,
                    is_bot=uid in self._bots,
                    last_chunk_offset_ns=open_track.last_commit_offset_ns if open_track else None,
                    decrypt_failures=self._decrypt_failures[uid],
                    dropped_packets=self._dropped[uid],
                    ignored_packets=self._ignored[uid],
                )
            )
        return SessionStatus(
            session_id=self.id,
            title=self.title,
            state=self.state,
            offset_ns=self.offset_now(),
            can_start=self.can_start,
            participants=participants,
            faults=list(self._faults),
            recording_started_offset_ns=(
                self._recording_started[0] if self._recording_started else None
            ),
            stop_reason=self._stop_reason.value if self._stop_reason else None,
            session_dir=str(self.vault.root),
        )
