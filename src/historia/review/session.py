"""Reviewing one session: read the effective transcript, write corrections.

``ReviewSession`` is the only writer of ``corrections/``. It:

- holds ``corrections/.lock`` while open for writing, so two windows never
  interleave events (a second one opens read-only or is refused);
- creates the frozen review base on the first correction, not on viewing;
- validates every event against the state in effect *before* appending it, so the
  journal only gains events that apply;
- never writes outside ``corrections/``: audio, STT runs and transcript exports are
  read-only here.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.core.models import samples_to_ns
from historia.review import fold as F
from historia.review.base import (
    BaseError,
    ReviewBase,
    corrections_dir,
    create_base,
    load_base,
    preview_lines,
)
from historia.review.journal import CORRECTIONS_FILE, SCHEMA_VERSION, CorrectionJournal
from historia.storage.journal import JournalRead
from historia.storage.lock import SessionLock
from historia.storage.vault import SessionVault
from historia.transcription.export import ExportError


class ReviewError(Exception):
    """A correction was refused; nothing was written."""


class ReviewLocked(ReviewError):
    """Another Historia window is reviewing this session."""


@dataclass(frozen=True)
class HistoryEntry:
    event: dict[str, Any]
    reverted_by: str | None  # id of a later event that undid this one


class ReviewSession:
    def __init__(
        self,
        vault: SessionVault,
        clock: Clock,
        *,
        write: bool = True,
        lock_timeout: float = 0.0,
    ):
        self.vault = vault
        self.clock = clock
        self.manifest = vault.read_manifest()
        self.base: ReviewBase | None = load_base(vault)  # BaseError propagates
        self.journal = CorrectionJournal(corrections_dir(vault) / CORRECTIONS_FILE)
        self.read_only = not write
        self._lock: SessionLock | None = None
        if write:
            corrections_dir(vault).mkdir(exist_ok=True)
            lock = SessionLock(corrections_dir(vault))
            if not lock.try_acquire(timeout=lock_timeout):
                raise ReviewLocked("this session is open for review in another Historia window")
            self._lock = lock
        self._preview_run: str | None = None
        self._chunks: dict[str, list[dict[str, Any]]] = {}
        try:
            self._load()
        except BaseException:
            self.close()
            raise

    # -- loading ----------------------------------------------------------------------

    def _load(self) -> None:
        if self.base is not None:
            read = self.journal.read()
            self.events: list[dict[str, Any]] = read.records
            self.journal_report: JournalRead = read
            base_lines, base_id = self.base.lines, self.base.id
        else:
            self.events, self.journal_report = [], JournalRead()
            try:
                self._preview_run, base_lines = preview_lines(self.vault)
            except (ExportError, FileNotFoundError) as e:
                raise ReviewError(f"this session has no transcript to review: {e}") from e
            base_id = None
        self.state = F.fold(base_lines, self.events, base_id=base_id)
        seqs = [e["seq"] for e in self.events if isinstance(e.get("seq"), int)]
        self._max_seq = max([self.state.revision, *seqs])

    def close(self) -> None:
        if self._lock is not None:
            self._lock.release()
            self._lock = None

    def __enter__(self) -> ReviewSession:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- reading -----------------------------------------------------------------------

    @property
    def writable(self) -> bool:
        """Open for writing and still holding the review lock."""
        return not self.read_only and self._lock is not None

    @property
    def revision(self) -> int:
        return self.state.revision

    @property
    def conflicts(self) -> list[F.Conflict]:
        return self.state.conflicts

    @property
    def stt_run_id(self) -> str:
        return self.base.stt_run_id if self.base else (self._preview_run or "")

    def lines(self, *, include_excluded: bool = True) -> list[F.EffectiveLine]:
        out = self.state.visible()
        return out if include_excluded else [x for x in out if x.excluded is None]

    def line(self, line_id: str) -> F.EffectiveLine:
        try:
            return self.state.lines[line_id]
        except KeyError:
            raise ReviewError(f"no line {line_id}") from None

    def at_revision(self, revision: int) -> F.FoldState:
        if self.base is None:
            return self.state
        return F.fold(self.base.lines, self.events, upto=revision, base_id=self.base.id)

    def participants(self) -> list[dict[str, Any]]:
        """People a line may be attributed to: participants who own a track.

        Never characters, never people whose audio was not recorded."""
        recorded = {t["participant_id"] for t in self.manifest.get("tracks", [])}
        return [p for p in self.manifest.get("participants", []) if p["id"] in recorded]

    def participant_name(self, participant_id: str) -> str:
        for p in self.manifest.get("participants", []):
            if p["id"] == participant_id:
                return p.get("display_name") or participant_id
        return participant_id

    def track_chunks(self, track_id: str) -> list[dict[str, Any]]:
        if track_id not in self._chunks:
            track = next(t for t in self.manifest.get("tracks", []) if t["id"] == track_id)
            self._chunks[track_id] = self.vault.read_chunks(
                track["participant_id"], track_id
            ).records
        return self._chunks[track_id]

    def track_span_ns(self, track_id: str) -> tuple[int, int]:
        chunks = self.track_chunks(track_id)
        if not chunks:
            return 0, 0
        last = chunks[-1]
        return (
            samples_to_ns(chunks[0]["start_sample"]),
            samples_to_ns(last["start_sample"] + last["sample_count"]),
        )

    def history(self, line_id: str) -> list[HistoryEntry]:
        """Applied events for this line, its split ancestors and its parts, by seq."""
        related = {line_id}
        line = self.state.lines.get(line_id)
        while line is not None and line.parent_id:
            related.add(line.parent_id)
            line = self.state.lines.get(line.parent_id)
        stack = [line_id]
        while stack:
            current = self.state.lines.get(stack.pop())
            if current is not None:
                related.update(current.children)
                stack.extend(current.children)
        reverted = {e["reverts"]: e["id"] for e in self.state.applied if e.get("reverts")}
        return [
            HistoryEntry(e, reverted.get(e["id"]))
            for e in self.state.applied
            if (e.get("target") or {}).get("line_id") in related
            or any(c.get("id") in related for c in (e.get("after") or {}).get("children", []))
        ]

    # -- writing -----------------------------------------------------------------------

    def correct_text(self, line_id: str, text: str, author: str, **kw: Any) -> dict | None:
        text = " ".join(text.split())
        if not text:
            raise ReviewError("a line cannot be empty; exclude it instead")
        return self._field_change("text", line_id, {"text": text}, author, **kw)

    def set_speaker(self, line_id: str, participant_id: str, author: str, **kw: Any) -> dict | None:
        if participant_id not in {p["id"] for p in self.participants()}:
            raise ReviewError(
                "a line can only be attributed to a recorded participant; mark a voice "
                "that is not a participant as excluded instead"
            )
        return self._field_change(
            "speaker", line_id, {"participant_id": participant_id}, author, **kw
        )

    def set_bounds(
        self, line_id: str, start_ns: int, end_ns: int, author: str, **kw: Any
    ) -> dict | None:
        start_ns, end_ns = int(start_ns), int(end_ns)
        if not start_ns < end_ns:
            raise ReviewError("start must be before end")
        lo, hi = self.track_span_ns(self.line(line_id).track_id)
        if start_ns < lo or end_ns > hi:
            raise ReviewError("bounds must stay within the recorded audio of this track")
        after = {"start_offset_ns": start_ns, "end_offset_ns": end_ns}
        return self._field_change("bounds", line_id, after, author, **kw)

    def exclude(self, line_id: str, category: str | None, author: str, **kw: Any) -> dict | None:
        """Hide a line from the effective transcript (``None`` restores it)."""
        if category is not None and category not in F.EXCLUDE_REASONS:
            raise ReviewError(f"unknown exclusion reason {category!r}")
        return self._field_change("exclude", line_id, {"excluded": category}, author, **kw)

    def mark_unclear(self, line_id: str, note: str | None, author: str, **kw: Any) -> dict | None:
        return self._field_change("unclear", line_id, {"unclear": note}, author, **kw)

    def mark_reviewed(self, line_id: str, reviewed: bool, author: str, **kw: Any) -> dict | None:
        return self._field_change("reviewed", line_id, {"reviewed": bool(reviewed)}, author, **kw)

    def split(
        self,
        line_id: str,
        at_ns: int,
        left_text: str,
        right_text: str,
        author: str,
        **kw: Any,
    ) -> dict:
        line = self._writable_line(line_id)
        texts = [" ".join(left_text.split()), " ".join(right_text.split())]
        if not all(texts):
            raise ReviewError("both parts of a split need text")
        event_id = new_id()
        children = [
            {"id": _child_id(line.id, f"split-{event_id}-{i}"), "text": t}
            for i, t in enumerate(texts)
        ]
        before = {
            "text": line.text,
            "start_offset_ns": line.start_offset_ns,
            "end_offset_ns": line.end_offset_ns,
        }
        after = {"at_ns": int(at_ns), "children": children}
        return self._write(
            [self._event("split", line, before, after, author, event_id=event_id, **kw)]
        )[0]

    def dismiss(self, key: str, author: str, **kw: Any) -> dict | None:
        if key in self.state.dismissed:
            return None
        return self._write([self._event("dismiss", None, {}, {"key": key}, author, **kw)])[0]

    def dismiss_many(self, keys: list[str], author: str, **kw: Any) -> list[dict]:
        """Several dismissals in one write (the odd-words pass)."""
        new = [k for k in dict.fromkeys(keys) if k not in self.state.dismissed]
        if not new:
            return []
        return self._write(
            [self._event("dismiss", None, {}, {"key": k}, author, **kw) for k in new]
        )

    def undismiss(self, key: str, author: str, **kw: Any) -> dict | None:
        if key not in self.state.dismissed:
            return None
        return self._write([self._event("undismiss", None, {}, {"key": key}, author, **kw)])[0]

    def correct_texts(
        self,
        changes: dict[str, str],
        author: str,
        *,
        reason: str | None = None,
        origin: dict[str, Any] | None = None,
        batch_id: str | None = None,
    ) -> str | None:
        """Several text corrections as one batch (bulk name fixes). All or nothing is
        validated first; returns the batch id, or None if nothing changes."""
        batch_id = batch_id or new_id()
        events = []
        for line_id, text in changes.items():
            text = " ".join(text.split())
            if not text:
                raise ReviewError("a line cannot be empty; exclude it instead")
            line = self._writable_line(line_id)
            if line.text == text:
                continue
            events.append(
                self._event(
                    "text",
                    line,
                    {"text": line.text},
                    {"text": text},
                    author,
                    reason=reason,
                    origin=origin or {"type": "bulk"},
                    batch_id=batch_id,
                )
            )
        if not events:
            return None
        self._write(events)
        return batch_id

    def revert(self, event_id: str, author: str, *, reason: str | None = None) -> dict:
        """Undo an event by appending its inverse. Only an event still in effect can
        be reverted (revert later changes first)."""
        target = next((e for e in self.state.applied if e["id"] == event_id), None)
        if target is None:
            raise ReviewError("that correction is not in effect")
        if any(e.get("reverts") == event_id for e in self.state.applied):
            raise ReviewError("that correction was already reverted")
        return self._write([self._inverse(target, author, reason)])[0]

    def revert_batch(self, batch_id: str, author: str, *, reason: str | None = None) -> int:
        targets = [
            e
            for e in self.state.applied
            if e.get("batch_id") == batch_id
            and not any(x.get("reverts") == e["id"] for x in self.state.applied)
        ]
        if not targets:
            raise ReviewError("nothing in that batch is in effect")
        undo_batch = new_id()
        events = []
        for t in reversed(targets):
            ev = self._inverse(t, author, reason)
            ev["batch_id"] = undo_batch
            events.append(ev)
        self._write(events)
        return len(events)

    # -- internals --------------------------------------------------------------------------

    def _writable_line(self, line_id: str) -> F.EffectiveLine:
        if self.read_only:
            raise ReviewError("this review is open read-only")
        line = self.line(line_id)
        if line.hidden:
            raise ReviewError("this line was split; correct its parts instead")
        return line

    def _field_change(
        self, kind: str, line_id: str, after: dict[str, Any], author: str, **kw: Any
    ) -> dict | None:
        line = self._writable_line(line_id)
        before = {k: line.value(k) for k in after}
        if before == after:
            return None
        return self._write([self._event(kind, line, before, after, author, **kw)])[0]

    def _inverse(self, target: dict[str, Any], author: str, reason: str | None) -> dict:
        kind = target["kind"]
        origin = {"type": "revert"}
        if kind == "split":
            line = self.line(target["target"]["line_id"])
            return self._event(
                "unsplit", line, {}, {}, author, reason=reason, origin=origin, reverts=target["id"]
            )
        if kind in ("dismiss", "undismiss"):
            inverse = "undismiss" if kind == "dismiss" else "dismiss"
            return self._event(
                inverse,
                None,
                {},
                dict(target["after"]),
                author,
                reason=reason,
                origin=origin,
                reverts=target["id"],
            )
        if kind == "unsplit":
            raise ReviewError("re-split the line instead of reverting an unsplit")
        line = self.line(target["target"]["line_id"])
        for name in target["after"]:
            if line.last_event_by_field.get(name) != target["id"]:
                raise ReviewError("a later correction changed this line; revert that one first")
        return self._event(
            kind,
            line,
            dict(target["after"]),
            dict(target["before"]),
            author,
            reason=reason,
            origin=origin,
            reverts=target["id"],
        )

    def _event(
        self,
        kind: str,
        line: F.EffectiveLine | None,
        before: dict[str, Any],
        after: dict[str, Any],
        author: str,
        *,
        reason: str | None = None,
        origin: dict[str, Any] | None = None,
        batch_id: str | None = None,
        reverts: str | None = None,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        if self.read_only:
            raise ReviewError("this review is open read-only")
        author = (author or "").strip()
        if not author:
            raise ReviewError("corrections need a reviewer name")
        target: dict[str, Any] = {"base_id": self.base.id if self.base else None}
        span = None
        supersedes: list[str] = []
        if line is not None:
            target["line_id"] = line.id
            span = {
                "track_id": line.track_id,
                "start_offset_ns": line.start_offset_ns,
                "end_offset_ns": line.end_offset_ns,
            }
            supersedes = sorted(
                {line.last_event_by_field[n] for n in after if n in line.last_event_by_field}
            )
        return {
            "schema_version": SCHEMA_VERSION,
            "id": event_id or new_id(),
            "seq": 0,  # assigned in _write
            "utc": iso_utc(self.clock.utc_now()),
            "author": author,
            "kind": kind,
            "target": target,
            "before": before,
            "after": after,
            "source_span": span,
            "reason": reason,
            "origin": origin or {"type": "manual"},
            "batch_id": batch_id,
            "supersedes": supersedes,
            "reverts": reverts,
        }

    def ensure_base(self, author: str) -> None:
        """Freeze the review base now (normally done by the first correction)."""
        if self.read_only:
            raise ReviewError("this review is open read-only")
        self._ensure_base(author)

    def _ensure_base(self, author: str) -> None:
        if self.base is not None:
            return
        base = create_base(self.vault, self.clock, author.strip(), run_id=self._preview_run)
        if [x["id"] for x in base.lines] != [x.id for x in self.state.lines.values()]:
            raise BaseError("the transcript changed while it was open; reopen the session")
        self.base = base

    def _write(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Validate every event in order against a scratch fold, then append each.

        Validation runs before anything is written, so a refused batch writes
        nothing. Each append is fsynced; a crash mid-batch leaves a prefix of the
        batch, which ``revert_batch`` can still undo.
        """
        if self.read_only:
            raise ReviewError("this review is open read-only")
        # Events of one batch touch different lines, so checking each against the
        # current state is exact.
        targets = [(e["target"] or {}).get("line_id") or e["after"].get("key") for e in events]
        if len(set(targets)) != len(targets):
            raise ReviewError("a batch may change each line only once")
        seq = self._max_seq  # >= state.revision, so every new seq is after it
        for e in events:
            seq += 1
            e["seq"] = seq
            problem = F.check_event(self.state, e)
            if problem:
                raise ReviewError(problem)
        self._ensure_base(events[0]["author"])
        for e in events:
            e["target"]["base_id"] = self.base.id
            self.journal.append(e)
            self._max_seq = e["seq"]
            self.events.append(e)
            F.apply_event(self.state, e)
        return events


def _child_id(parent_id: str, name: str) -> str:
    return str(uuid.uuid5(uuid.UUID(parent_id), name))


def open_review(vault: SessionVault, clock: Clock, *, write: bool = True) -> ReviewSession:
    """Open for writing if possible; read-only if another window holds the review."""
    try:
        return ReviewSession(vault, clock, write=write)
    except ReviewLocked:
        if not write:
            raise
        return ReviewSession(vault, clock, write=False)


def describe_event(ev: dict[str, Any], names: Iterable[tuple[str, str]] = ()) -> str:
    """One readable line for history views and the CLI."""
    who = dict(names)
    kind, before, after = ev["kind"], ev.get("before") or {}, ev.get("after") or {}
    if kind == "text":
        return f"text: “{before.get('text')}” → “{after.get('text')}”"
    if kind == "speaker":
        b, a = before.get("participant_id"), after.get("participant_id")
        return f"speaker: {who.get(b, b)} → {who.get(a, a)}"
    if kind == "bounds":

        def t(ns: int | None) -> str:
            return "?" if ns is None else f"{ns / 1e9:.2f}s"

        return (
            f"time: {t(before.get('start_offset_ns'))}–{t(before.get('end_offset_ns'))} → "
            f"{t(after.get('start_offset_ns'))}–{t(after.get('end_offset_ns'))}"
        )
    if kind == "exclude":
        return f"excluded: {after.get('excluded')}" if after.get("excluded") else "restored"
    if kind == "unclear":
        note = after.get("unclear")
        return (
            "unclear mark removed"
            if note is None
            else f"marked unclear{': ' + note if note else ''}"
        )
    if kind == "reviewed":
        return "marked reviewed" if after.get("reviewed") else "review mark removed"
    if kind == "split":
        parts = [c["text"] for c in after.get("children", [])]
        return "split into: " + " | ".join(f"“{p}”" for p in parts)
    if kind == "unsplit":
        return "split undone"
    return f"{kind}: {after.get('key', '')}"


__all__ = [
    "HistoryEntry",
    "ReviewError",
    "ReviewLocked",
    "ReviewSession",
    "describe_event",
    "open_review",
]
