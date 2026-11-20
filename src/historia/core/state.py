"""Session state machine (docs/architecture.md, "Session state machine").

Deviation recorded in architecture.md: ``Ready -> Connected`` exists because a new,
unresolved participant can join before recording starts, which makes the roster
unresolved again.
"""

from enum import StrEnum


class SessionState(StrEnum):
    DRAFT = "draft"
    CONNECTED = "connected"
    READY = "ready"
    RECORDING = "recording"
    FINALIZING = "finalizing"
    CAPTURED = "captured"
    INTERRUPTED = "interrupted"
    TRANSCRIBING = "transcribing"
    TRANSCRIBED = "transcribed"
    TRANSCRIPTION_FAILED = "transcription_failed"


S = SessionState

TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    S.DRAFT: frozenset({S.CONNECTED}),
    S.CONNECTED: frozenset({S.READY, S.DRAFT}),
    S.READY: frozenset({S.RECORDING, S.CONNECTED, S.DRAFT}),
    S.RECORDING: frozenset({S.FINALIZING}),
    S.FINALIZING: frozenset({S.CAPTURED, S.INTERRUPTED}),
    S.CAPTURED: frozenset({S.TRANSCRIBING}),
    S.INTERRUPTED: frozenset({S.TRANSCRIBING}),
    S.TRANSCRIBING: frozenset({S.TRANSCRIBED, S.TRANSCRIPTION_FAILED}),
    S.TRANSCRIPTION_FAILED: frozenset({S.TRANSCRIBING}),
    S.TRANSCRIBED: frozenset({S.TRANSCRIBING}),  # re-run with another model/settings
}

#: States in which capture has ended and source audio must no longer change.
CAPTURE_TERMINAL = frozenset(
    {S.CAPTURED, S.INTERRUPTED, S.TRANSCRIBING, S.TRANSCRIBED, S.TRANSCRIPTION_FAILED}
)

#: States a crashed application can leave behind that recovery must resolve.
NEEDS_RECOVERY = frozenset({S.RECORDING, S.FINALIZING})


class IllegalTransition(Exception):
    def __init__(self, current: SessionState, target: SessionState):
        super().__init__(f"illegal session transition {current} -> {target}")
        self.current = current
        self.target = target


def check_transition(current: SessionState, target: SessionState) -> None:
    if target not in TRANSITIONS[current]:
        raise IllegalTransition(current, target)
