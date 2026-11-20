"""Per-session consent roster.

Consent is a runtime state: everyone starts PENDING, joining never implies consent,
and only CONSENTED permits recording. The roster knows who is present so readiness
can be computed for the people actually in the channel.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from historia.core.models import ConsentChange, ConsentState, Participant


@dataclass
class RosterEntry:
    participant: Participant
    consent: ConsentState = ConsentState.PENDING
    present: bool = False
    history: list[ConsentChange] = field(default_factory=list)


class UnknownParticipant(KeyError):
    pass


class ConsentRoster:
    def __init__(self) -> None:
        self._by_user: dict[str, RosterEntry] = {}

    def entry(self, discord_user_id: str) -> RosterEntry:
        try:
            return self._by_user[discord_user_id]
        except KeyError:
            raise UnknownParticipant(discord_user_id) from None

    def get(self, discord_user_id: str) -> RosterEntry | None:
        return self._by_user.get(discord_user_id)

    def add(self, participant: Participant) -> RosterEntry:
        if participant.discord_user_id in self._by_user:
            raise ValueError(f"participant {participant.discord_user_id} already on roster")
        entry = RosterEntry(participant=participant)
        self._by_user[participant.discord_user_id] = entry
        return entry

    def entries(self) -> list[RosterEntry]:
        return list(self._by_user.values())

    def present(self) -> list[RosterEntry]:
        return [e for e in self._by_user.values() if e.present]

    def record(self, change: ConsentChange, discord_user_id: str) -> RosterEntry:
        entry = self.entry(discord_user_id)
        if change.participant_id != entry.participant.id:
            raise ValueError("consent change does not belong to this participant")
        entry.consent = change.state
        entry.history.append(change)
        return entry

    def resolved(self) -> bool:
        """True when every present participant has a non-pending decision.

        An empty channel is not resolved: there is nobody to record.
        """
        present = self.present()
        return bool(present) and all(e.consent.resolved for e in present)

    def may_record(self, discord_user_id: str) -> bool:
        entry = self._by_user.get(discord_user_id)
        return entry is not None and entry.present and entry.consent.affirmative

    def pending_present(self) -> list[RosterEntry]:
        return [e for e in self.present() if not e.consent.resolved]
