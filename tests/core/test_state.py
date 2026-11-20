"""Guards: a session labelled Captured, or recording, by a path the design forbids."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from historia.core.state import (
    CAPTURE_TERMINAL,
    TRANSITIONS,
    IllegalTransition,
    SessionState,
    check_transition,
)

S = SessionState


def test_happy_path_is_legal() -> None:
    path = [
        S.DRAFT,
        S.CONNECTED,
        S.READY,
        S.RECORDING,
        S.FINALIZING,
        S.CAPTURED,
        S.TRANSCRIBING,
        S.TRANSCRIBED,
    ]
    for a, b in zip(path, path[1:], strict=False):
        check_transition(a, b)


def test_only_ready_can_start_recording() -> None:
    sources = {s for s, targets in TRANSITIONS.items() if S.RECORDING in targets}
    assert sources == {S.READY}


def test_captured_is_reachable_only_from_finalizing() -> None:
    sources = {s for s, targets in TRANSITIONS.items() if S.CAPTURED in targets}
    assert sources == {S.FINALIZING}


def test_recording_can_only_go_to_finalizing() -> None:
    assert TRANSITIONS[S.RECORDING] == {S.FINALIZING}


def test_capture_terminal_states_never_return_to_recording() -> None:
    for s in CAPTURE_TERMINAL:
        assert S.RECORDING not in TRANSITIONS[s]
        assert S.READY not in TRANSITIONS[s]


@given(st.sampled_from(list(S)), st.sampled_from(list(S)))
def test_check_transition_matches_table(a: SessionState, b: SessionState) -> None:
    if b in TRANSITIONS[a]:
        check_transition(a, b)
    else:
        with pytest.raises(IllegalTransition):
            check_transition(a, b)
