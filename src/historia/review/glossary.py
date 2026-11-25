"""The campaign glossary: canonical spellings and their misheard variants (ADR 0010).

One glossary per Chronicle, kept as append-only events in two places:

- ``<Chronicle>/glossary/glossary.jsonl`` (travels with the Chronicle), and
- a per-user mirror, ``%APPDATA%\\Historia\\glossaries\\<chronicle_id>\\glossary.jsonl``.

Every event has a UUID, so the two copies are merged by union whenever a
Chronicle is opened (``reconcile``). Restoring an older backup of a session or of
the whole Chronicle therefore cannot erase later glossary work: the next open
puts the missing events back and says so. To drop glossary work on purpose,
retire the entry or remove the variant (new events).

An entry is a spelling target, not an entity: it never claims two mentions are
the same character (Phase 5). Participants are never entries; entries are never
speakers. The glossary never changes transcript text by itself: it only feeds
suggestions a reviewer accepts or rejects, and STT runs that record which
glossary revision they used.

Event types::

    entry_created      {entry_id, canonical, note}
                       (older events also carry ``kind``; it is ignored, see
                       ADR 0010: a category describes an entity, not a spelling)
    entry_renamed      {entry_id, canonical}
    entry_retired      {entry_id}
    entry_restored     {entry_id}
    entry_removed      {entry_id}   gone for good: not listed, cannot be restored,
                                    its spellings may be offered again
    variant_added      {entry_id, spelling, ambiguous}
    variant_marked     {entry_id, spelling, ambiguous}
    variant_removed    {entry_id, spelling}
    spelling_rejected  {spelling, entry_id | None, note}   "this is not that name"
    rejection_withdrawn {spelling, entry_id | None}

Each event also has ``id``, ``lamport`` (causal order), ``utc``, ``author`` and ``origin`` (session,
correction or batch, STT run), which stays meaningful even if the session's
review journal is later replaced by an older backup.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.review.matching import fold
from historia.storage.chronicle import Chronicle
from historia.storage.journal import JournalRead, append_jsonl, dumps, read_jsonl
from historia.storage.lock import SessionLock

GLOSSARY_DIR = "glossary"
GLOSSARY_FILE = "glossary.jsonl"
SCHEMA_VERSION = 1
LOCK_TIMEOUT_S = 3.0


class GlossaryError(Exception):
    pass


def default_mirror_root() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "Historia" / "glossaries"


@dataclass
class Variant:
    spelling: str
    ambiguous: bool
    origin: dict[str, Any]
    added_utc: str


@dataclass
class Entry:
    id: str
    canonical: str
    note: str
    origin: dict[str, Any]
    retired: bool = False
    variants: dict[str, Variant] = field(default_factory=dict)  # folded spelling -> variant


@dataclass
class Rejection:
    spelling: str
    entry_id: str | None
    note: str
    origin: dict[str, Any]


@dataclass
class ReconcileReport:
    added_to_chronicle: int = 0
    added_to_mirror: int = 0
    unreadable: list[str] = field(default_factory=list)  # "<copy>: line N" / "torn tail"
    mirror_error: str | None = None

    @property
    def restored(self) -> int:
        return self.added_to_chronicle + self.added_to_mirror

    def message(self) -> str | None:
        parts = []
        if self.added_to_chronicle:
            parts.append(
                f"{self.added_to_chronicle} glossary change(s) were missing from this "
                "Chronicle (an older backup?) and were restored from your local copy"
            )
        if self.added_to_mirror:
            parts.append(
                f"{self.added_to_mirror} glossary change(s) from this Chronicle were added "
                "to your local copy"
            )
        if self.mirror_error:
            parts.append(f"the local glossary copy could not be updated: {self.mirror_error}")
        return "; ".join(parts) + "." if parts else None


def _origin(origin: dict[str, Any] | None) -> dict[str, Any]:
    return dict(origin or {"type": "manual"})


class Glossary:
    def __init__(self, chronicle: Chronicle, clock: Clock, mirror_root: Path | None = None):
        self.chronicle = chronicle
        self.clock = clock
        self.dir = chronicle.root / GLOSSARY_DIR
        self.path = self.dir / GLOSSARY_FILE
        root = mirror_root if mirror_root is not None else default_mirror_root()
        self.mirror_path = root / chronicle.id / GLOSSARY_FILE
        self.events: list[dict[str, Any]] = []
        self.entries: dict[str, Entry] = {}
        self.rejections: dict[tuple[str, str | None], Rejection] = {}
        self.problems: list[str] = []
        self.removed: set[str] = set()  # ids of removed entries; later events on them are ignored
        self.last_reconcile = ReconcileReport()
        self.reload()

    # -- reading --------------------------------------------------------------------------

    @property
    def revision(self) -> int:
        """Number of glossary events; recorded by suggestions and STT runs."""
        return len(self.events)

    def _read_both(self) -> tuple[JournalRead, JournalRead]:
        return read_jsonl(self.path), read_jsonl(self.mirror_path)

    def reload(self) -> None:
        local, mirror = self._read_both()
        merged: dict[str, dict[str, Any]] = {}
        for rec in [*local.records, *mirror.records]:
            if isinstance(rec.get("id"), str):
                merged.setdefault(rec["id"], rec)
        # Causal order: each event's Lamport number exceeds every event its writer had
        # seen, so an entry always folds before its variants, whichever copy it came from.
        self.events = sorted(
            merged.values(), key=lambda e: (e.get("lamport", 0), e.get("utc", ""), e["id"])
        )
        self._fold()

    def _fold(self) -> None:
        self.entries, self.rejections, self.problems = {}, {}, []
        self.removed = set()
        for e in self.events:
            problem = self._apply(e)
            if problem:
                self.problems.append(f"{e.get('type')} {e.get('id')}: {problem}")

    def _apply(self, e: dict[str, Any]) -> str | None:
        t = e.get("type")
        entry = self.entries.get(e.get("entry_id") or "")
        if t == "entry_created":
            if e["entry_id"] in self.entries:
                return "entry already exists"
            self.entries[e["entry_id"]] = Entry(
                e["entry_id"],
                e["canonical"],
                e.get("note", ""),
                e.get("origin", {}),
            )
            return None
        if t in ("spelling_rejected", "rejection_withdrawn"):
            key = (fold(e["spelling"]), e.get("entry_id"))
            if t == "spelling_rejected":
                self.rejections[key] = Rejection(
                    e["spelling"], e.get("entry_id"), e.get("note", ""), e.get("origin", {})
                )
            else:
                self.rejections.pop(key, None)
            return None
        if e.get("entry_id") in self.removed:
            return None  # e.g. merged from another copy after the removal
        if entry is None:
            return "unknown entry"
        if t == "entry_removed":
            del self.entries[entry.id]
            self.removed.add(entry.id)
            # "Not this name" answers about the entry go with it.
            self.rejections = {k: r for k, r in self.rejections.items() if k[1] != entry.id}
        elif t == "entry_renamed":
            entry.canonical = e["canonical"]
        elif t == "entry_retired":
            entry.retired = True
        elif t == "entry_restored":
            entry.retired = False
        elif t == "variant_added":
            entry.variants[fold(e["spelling"])] = Variant(
                e["spelling"], bool(e.get("ambiguous")), e.get("origin", {}), e.get("utc", "")
            )
        elif t == "variant_marked":
            v = entry.variants.get(fold(e["spelling"]))
            if v is None:
                return "unknown variant"
            v.ambiguous = bool(e.get("ambiguous"))
        elif t == "variant_removed":
            entry.variants.pop(fold(e["spelling"]), None)
        else:
            return f"unknown event type {t!r}"
        return None

    def active_entries(self) -> list[Entry]:
        return sorted(
            (x for x in self.entries.values() if not x.retired), key=lambda x: fold(x.canonical)
        )

    def find_canonical(self, spelling: str) -> Entry | None:
        key = fold(spelling)
        return next((x for x in self.active_entries() if fold(x.canonical) == key), None)

    def entries_with_variant(self, spelling: str) -> list[tuple[Entry, Variant]]:
        key = fold(spelling)
        return [(x, x.variants[key]) for x in self.active_entries() if key in x.variants]

    def is_rejected(self, spelling: str, entry_id: str | None) -> bool:
        key = fold(spelling)
        return (key, entry_id) in self.rejections or (key, None) in self.rejections

    def hotword_terms(self) -> list[str]:
        """Canonical spellings of active entries, for an opt-in hotword STT run."""
        return [x.canonical for x in self.active_entries()]

    # -- writing ------------------------------------------------------------------------

    def _event(self, type_: str, author: str, origin: dict | None, **fields: Any) -> dict:
        author = (author or "").strip()
        if not author:
            raise GlossaryError("glossary changes need a reviewer name")
        return {
            "schema_version": SCHEMA_VERSION,
            "id": new_id(),
            "utc": iso_utc(self.clock.utc_now()),
            "author": author,
            "type": type_,
            "origin": _origin(origin),
            **fields,
        }

    def _write(self, events: list[dict[str, Any]]) -> None:
        """Append to the Chronicle copy (must succeed), then to the mirror (best
        effort: a failure is reported and repaired by the next reconcile)."""
        self.dir.mkdir(exist_ok=True)
        lock = SessionLock(self.dir)
        if not lock.try_acquire(timeout=LOCK_TIMEOUT_S):
            raise GlossaryError("the glossary is being changed by another Historia window")
        try:
            self.reload()  # pick up changes another window made
            base = max((e.get("lamport", 0) for e in self.events), default=0)
            for i, e in enumerate(events):
                e["lamport"] = base + 1 + i
                problem = self._check(e)
                if problem:
                    raise GlossaryError(problem)
                self._apply(e)
            for e in events:
                append_jsonl(self.path, e)
            try:
                self.mirror_path.parent.mkdir(parents=True, exist_ok=True)
                for e in events:
                    append_jsonl(self.mirror_path, e)
            except OSError as err:
                self.last_reconcile.mirror_error = str(err)
        finally:
            self.reload()
            lock.release()

    def _check(self, e: dict[str, Any]) -> str | None:
        t = e["type"]
        if t == "entry_created":
            if not e["canonical"].strip():
                return "a glossary entry needs a spelling"
            if self.find_canonical(e["canonical"]):
                return f"{e['canonical']} is already in the glossary"
            return None
        if t in ("spelling_rejected", "rejection_withdrawn"):
            return None if e["spelling"].strip() else "empty spelling"
        if e.get("entry_id") not in self.entries:
            return "unknown glossary entry"
        if t in ("variant_added", "variant_marked", "variant_removed"):
            entry = self.entries[e["entry_id"]]
            if not e["spelling"].strip():
                return "empty spelling"
            if t == "variant_added" and fold(e["spelling"]) == fold(entry.canonical):
                return "a variant must differ from the canonical spelling"
        return None

    def add_entry(
        self,
        canonical: str,
        author: str,
        *,
        note: str = "",
        variants: list[str] | None = None,
        ambiguous: set[str] | None = None,
        origin: dict[str, Any] | None = None,
    ) -> str:
        """Create an entry, optionally with variants, in one write. Returns its id."""
        entry_id = new_id()
        events = [
            self._event(
                "entry_created",
                author,
                origin,
                entry_id=entry_id,
                canonical=" ".join(canonical.split()),
                note=note,
            )
        ]
        amb = {fold(a) for a in ambiguous or set()}
        for v in dict.fromkeys(variants or []):
            if fold(v) != fold(canonical):
                events.append(
                    self._event(
                        "variant_added",
                        author,
                        origin,
                        entry_id=entry_id,
                        spelling=" ".join(v.split()),
                        ambiguous=fold(v) in amb,
                    )
                )
        self._write(events)
        return entry_id

    def add_variant(
        self,
        entry_id: str,
        spelling: str,
        author: str,
        *,
        ambiguous: bool = False,
        origin: dict[str, Any] | None = None,
    ) -> bool:
        """Record a misheard spelling. Returns False if it was already known."""
        entry = self.entries.get(entry_id)
        if entry is not None and fold(spelling) in entry.variants:
            return False
        self._write(
            [
                self._event(
                    "variant_added",
                    author,
                    origin,
                    entry_id=entry_id,
                    spelling=" ".join(spelling.split()),
                    ambiguous=ambiguous,
                )
            ]
        )
        return True

    def mark_variant(self, entry_id: str, spelling: str, ambiguous: bool, author: str) -> None:
        self._write(
            [
                self._event(
                    "variant_marked",
                    author,
                    None,
                    entry_id=entry_id,
                    spelling=spelling,
                    ambiguous=ambiguous,
                )
            ]
        )

    def remove_variant(self, entry_id: str, spelling: str, author: str) -> None:
        self._write(
            [self._event("variant_removed", author, None, entry_id=entry_id, spelling=spelling)]
        )

    def rename(self, entry_id: str, canonical: str, author: str) -> None:
        self._write(
            [
                self._event(
                    "entry_renamed",
                    author,
                    None,
                    entry_id=entry_id,
                    canonical=" ".join(canonical.split()),
                )
            ]
        )

    def retire(self, entry_id: str, author: str) -> None:
        self._write([self._event("entry_retired", author, None, entry_id=entry_id)])

    def restore(self, entry_id: str, author: str) -> None:
        self._write([self._event("entry_restored", author, None, entry_id=entry_id)])

    def remove_entry(self, entry_id: str, author: str) -> None:
        """Remove an entry added by mistake, with its variants and the "not this name"
        answers about it. Unlike retiring, it cannot be restored and is no longer
        listed. It is still an event (the two copies merge by union, so deleting
        lines would only bring them back). Transcript corrections made with it stay;
        they are undone from the line's history."""
        self._write([self._event("entry_removed", author, None, entry_id=entry_id)])

    def reject_spelling(
        self,
        spelling: str,
        author: str,
        *,
        entry_id: str | None = None,
        note: str = "",
        origin: dict[str, Any] | None = None,
    ) -> None:
        """Record that ``spelling`` is not ``entry_id`` (or not a name at all), so it is
        not suggested again in any session."""
        self.reject_spellings([spelling], author, entry_id=entry_id, note=note, origin=origin)

    def reject_spellings(
        self,
        spellings: list[str],
        author: str,
        *,
        entry_id: str | None = None,
        note: str = "",
        origin: dict[str, Any] | None = None,
    ) -> None:
        """:meth:`reject_spelling` for several spellings, in one write."""
        if not spellings:
            return
        self._write(
            [
                self._event(
                    "spelling_rejected",
                    author,
                    origin,
                    spelling=spelling,
                    entry_id=entry_id,
                    note=note,
                )
                for spelling in spellings
            ]
        )

    def withdraw_rejection(
        self, spelling: str, author: str, *, entry_id: str | None = None
    ) -> None:
        self._write(
            [self._event("rejection_withdrawn", author, None, spelling=spelling, entry_id=entry_id)]
        )

    # -- durability ---------------------------------------------------------------------

    def reconcile(self) -> ReconcileReport:
        """Union the Chronicle copy and the per-user mirror; each gains what it lacks."""
        report = ReconcileReport()
        self.dir.mkdir(exist_ok=True)
        lock = SessionLock(self.dir)
        if not lock.try_acquire(timeout=LOCK_TIMEOUT_S):
            raise GlossaryError("the glossary is being changed by another Historia window")
        try:
            local, mirror = self._read_both()
            for name, read in (("Chronicle copy", local), ("local copy", mirror)):
                report.unreadable += [f"{name}: line {n}" for n in read.bad_lines]
                if read.torn_tail:
                    report.unreadable.append(f"{name}: torn last line")
            have_local = {r.get("id") for r in local.records}
            have_mirror = {r.get("id") for r in mirror.records}
            for rec in mirror.records:
                if rec.get("id") and rec["id"] not in have_local:
                    self.dir.mkdir(exist_ok=True)
                    append_jsonl(self.path, rec)
                    have_local.add(rec["id"])
                    report.added_to_chronicle += 1
            try:
                for rec in local.records:
                    if rec.get("id") and rec["id"] not in have_mirror:
                        self.mirror_path.parent.mkdir(parents=True, exist_ok=True)
                        append_jsonl(self.mirror_path, rec)
                        have_mirror.add(rec["id"])
                        report.added_to_mirror += 1
            except OSError as e:
                report.mirror_error = str(e)
        finally:
            lock.release()
        self.reload()
        self.last_reconcile = report
        return report

    def export_to(self, path: Path) -> int:
        """Write every glossary event to ``path`` (JSONL). Returns the count."""
        path.write_bytes("".join(dumps(e) + "\n" for e in self.events).encode("utf-8"))
        return len(self.events)

    def import_preview(self, path: Path) -> list[dict[str, Any]]:
        """Events in ``path`` that this glossary does not have yet."""
        known = {e["id"] for e in self.events}
        return [
            r
            for r in read_jsonl(path).records
            if isinstance(r.get("id"), str) and r.get("type") and r["id"] not in known
        ]

    def import_from(self, path: Path) -> int:
        """Union-merge another glossary export. Returns the number of new events."""
        new = self.import_preview(path)
        if not new:
            return 0
        self.dir.mkdir(exist_ok=True)
        lock = SessionLock(self.dir)
        if not lock.try_acquire(timeout=LOCK_TIMEOUT_S):
            raise GlossaryError("the glossary is being changed by another Historia window")
        try:
            for e in new:
                append_jsonl(self.path, e)
            try:
                self.mirror_path.parent.mkdir(parents=True, exist_ok=True)
                for e in new:
                    append_jsonl(self.mirror_path, e)
            except OSError as err:
                self.last_reconcile.mirror_error = str(err)
        finally:
            lock.release()
        self.reload()
        return len(new)


def open_glossary(
    chronicle: Chronicle, clock: Clock, mirror_root: Path | None = None
) -> tuple[Glossary, ReconcileReport]:
    """Open a Chronicle's glossary and reconcile it with the per-user mirror."""
    g = Glossary(chronicle, clock, mirror_root)
    return g, g.reconcile()
