"""Consent to send transcript text to a model provider (ADR 0015).

Separate from consent to record: per session, per participant and per provider,
recorded by the operator in the session's append-only ``audit.jsonl``. Without a record
the answer is no, and the latest record wins. Text already sent cannot be recalled:
withdrawing affects later runs only.
"""

from __future__ import annotations

from collections.abc import Mapping

from historia.core.clock import Clock, iso_utc
from historia.storage.lock import SessionLock
from historia.storage.vault import SessionVault

EVENT = "model_text_consent"


class TextConsentError(Exception):
    pass


def current(vault: SessionVault, provider: str) -> dict[str, bool]:
    """participant id -> latest recorded answer for ``provider``."""
    out: dict[str, bool] = {}
    for e in vault.read_audit().records:
        if e.get("event") == EVENT and e.get("provider") == provider:
            out[e["participant_id"]] = e.get("agreed") is True
    return out


def agreed(vault: SessionVault, provider: str) -> set[str]:
    return {pid for pid, yes in current(vault, provider).items() if yes}


def record(
    vault: SessionVault,
    clock: Clock,
    provider: str,
    answers: Mapping[str, bool],
    by: str,
) -> int:
    """Append the answers that differ from the recorded ones; returns how many."""
    by = by.strip()
    if not by:
        raise TextConsentError("recording agreement needs the operator's name")
    known = {p["id"] for p in vault.read_manifest().get("participants", [])}
    unknown = set(answers) - known
    if unknown:
        raise TextConsentError("only this session's participants can agree")
    lock = SessionLock(vault.root)
    if not lock.try_acquire(timeout=1.0):
        raise TextConsentError("the session is in use (recording, transcription, or another run)")
    try:
        before = current(vault, provider)
        changed = {p: bool(a) for p, a in answers.items() if before.get(p, False) != bool(a)}
        for pid, answer in changed.items():
            vault.audit(
                {
                    "event": EVENT,
                    "utc": iso_utc(clock.utc_now()),
                    "offset_ns": None,
                    "session_id": vault.id,
                    "participant_id": pid,
                    "provider": provider,
                    "agreed": answer,
                    "recorded_by": by,
                }
            )
        return len(changed)
    finally:
        lock.release()
