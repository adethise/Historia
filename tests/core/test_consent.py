"""Guards: recording someone whose consent is not affirmative."""

from historia.core.consent import ConsentRoster
from historia.core.models import ConsentChange, ConsentState, Participant


def _change(p: Participant, state: ConsentState) -> ConsentChange:
    return ConsentChange(p.id, state, 0, "2026-01-01T00:00:00.000000Z", "operator")


def _roster(*names: str) -> tuple[ConsentRoster, list[Participant]]:
    roster = ConsentRoster()
    people = []
    for i, n in enumerate(names):
        p = Participant(id=f"p{i}", discord_user_id=str(100 + i), display_name=n)
        roster.add(p).present = True
        people.append(p)
    return roster, people


def test_new_participant_is_pending_and_not_recordable() -> None:
    roster, (a,) = _roster("A")
    assert roster.entry(a.discord_user_id).consent is ConsentState.PENDING
    assert not roster.may_record(a.discord_user_id)
    assert not roster.resolved()


def test_resolved_needs_every_present_participant_decided() -> None:
    roster, (a, b) = _roster("A", "B")
    roster.record(_change(a, ConsentState.CONSENTED), a.discord_user_id)
    assert not roster.resolved()
    roster.record(_change(b, ConsentState.EXCLUDED), b.discord_user_id)
    assert roster.resolved()


def test_excluded_and_withdrawn_are_never_recordable() -> None:
    roster, (a, b) = _roster("A", "B")
    roster.record(_change(a, ConsentState.EXCLUDED), a.discord_user_id)
    roster.record(_change(b, ConsentState.CONSENTED), b.discord_user_id)
    roster.record(_change(b, ConsentState.WITHDRAWN), b.discord_user_id)
    assert not roster.may_record(a.discord_user_id)
    assert not roster.may_record(b.discord_user_id)
    assert len(roster.entry(b.discord_user_id).history) == 2


def test_absent_participant_is_not_recordable_even_if_consented() -> None:
    roster, (a,) = _roster("A")
    roster.record(_change(a, ConsentState.CONSENTED), a.discord_user_id)
    roster.entry(a.discord_user_id).present = False
    assert not roster.may_record(a.discord_user_id)


def test_absent_pending_participant_does_not_block_readiness() -> None:
    roster, (a, b) = _roster("A", "B")
    roster.record(_change(a, ConsentState.CONSENTED), a.discord_user_id)
    roster.entry(b.discord_user_id).present = False
    assert roster.resolved()


def test_empty_channel_is_not_resolved() -> None:
    assert not ConsentRoster().resolved()


def test_unknown_user_is_not_recordable() -> None:
    assert not ConsentRoster().may_record("999")
