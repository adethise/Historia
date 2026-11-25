"""Labels in effect: the current run's, overlaid by what people said (ADR 0015).

``corrections/labels.jsonl`` is an append-only journal under the review lock, separate
from ``corrections.jsonl``: labels never change the transcript or its revision.

Event kinds:

========  ==================================================================
set       a person's labels for a line (``origin: corrected``)
accept    the labels shown, confirmed by a person (``origin: accepted``)
use_run   which run provides the model's labels (None: the newest completed)
undo      puts back what an earlier event replaced (``reverts``)
========  ==================================================================

A person's value is kept whole, with the hash of the text it was given for, so it
survives new runs. If the text changed since, the label is *stale*: still shown, never
silently dropped or re-guessed. ``check`` compares every event's ``before`` with the
state in effect, so the journal only gains events that apply.
"""

from __future__ import annotations

import json
import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.review.base import corrections_dir
from historia.review.fold import EffectiveLine
from historia.review.session import ReviewError, ReviewSession
from historia.skills.classify.attention import DOUBT, Reason, reasons
from historia.skills.classify.run import list_runs, load_results, runs_dir
from historia.skills.classify.schema import DIMENSIONS, TOPICS, LabelSet
from historia.skills.classify.windows import text_hash
from historia.storage.atomic import replace_file, write_new_file
from historia.storage.journal import JournalRead, append_jsonl, dumps, read_jsonl
from historia.storage.vault import SessionVault

LABELS_FILE = "labels.jsonl"
SCHEMA_VERSION = 1
CHECK_FILE = "check-sample.json"
CHECK_EVENTS, CHECK_UNREAL, CHECK_LOW = 12, 6, 6

#: What a line without any label starts from when a person labels it.
BLANK = LabelSet(("unclear",), "unclear", "unclear", "unclear", "unclear")

Human = dict[str, Any]  # {"origin", "sets", "text_sha256"}


@dataclass(frozen=True)
class ExchangeKey:
    window: str
    number: int | None  # None: the model put the line in no exchange


@dataclass(frozen=True)
class ModelLabel:
    sets: tuple[LabelSet, ...]
    text_sha256: str
    exchange: ExchangeKey


@dataclass(frozen=True)
class LineLabel:
    """The labels in effect for one line."""

    line_id: str
    status: str  # labelled, unlabelled, withheld
    origin: str | None  # model, accepted, corrected
    sets: tuple[LabelSet, ...] = ()
    stale: bool = False
    model: ModelLabel | None = None
    reasons: tuple[Reason, ...] = ()

    @property
    def asserts_event(self) -> bool:
        return any(s.asserts_event for s in self.sets)

    @property
    def rank(self) -> int | None:
        """How urgently a person should look (1 first); None if there is no reason to."""
        return min((r.rank for r in self.reasons), default=None)


@dataclass(frozen=True)
class ExchangeView:
    key: ExchangeKey
    what: str
    outcome: str
    doubt: str | None
    line_ids: tuple[str, ...]


@dataclass
class LabelState:
    human: dict[str, Human] = field(default_factory=dict)
    chosen_run: str | None = None
    revision: int = 0
    applied: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[tuple[Any, str]] = field(default_factory=list)  # (event id, reason)


LINE_KINDS = ("set", "accept")


def _human_problem(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("origin") not in ("accepted", "corrected"):
        return "a label needs its origin"
    if not isinstance(value.get("text_sha256"), str) or not value.get("sets"):
        return "a label needs its text hash and at least one label set"
    try:
        for s in value["sets"]:
            LabelSet.from_dict(s)
    except (ValueError, KeyError, TypeError) as e:
        return f"invalid label: {e}"
    return None


def check(state: LabelState, ev: dict[str, Any]) -> str | None:
    """Why ``ev`` cannot apply (None if it can). Never mutates."""
    seq = ev.get("seq")
    if not isinstance(seq, int) or seq <= state.revision:
        return f"seq {seq!r} is not after revision {state.revision}"
    kind, target = ev.get("kind"), ev.get("target") or {}
    if kind not in (*LINE_KINDS, "use_run", "undo"):
        return f"unknown kind {kind!r}"
    if kind == "use_run" or (kind == "undo" and "line_id" not in target):
        if ev.get("before") != state.chosen_run:
            return "another run was chosen meanwhile"
        return None
    line_id = target.get("line_id")
    if not line_id:
        return "a label needs a line"
    if ev.get("before") != state.human.get(line_id):
        return "this line's label changed meanwhile"
    if kind in LINE_KINDS and ev.get("after") is None:
        return "a label cannot be empty"
    return _human_problem(ev.get("after"))


def apply(state: LabelState, ev: dict[str, Any]) -> None:
    """Apply an event that ``check`` accepted."""
    state.revision = ev["seq"]
    state.applied.append(ev)
    line_id = (ev.get("target") or {}).get("line_id")
    if line_id is None:
        state.chosen_run = ev["after"]
    elif ev["after"] is None:
        state.human.pop(line_id, None)
    else:
        state.human[line_id] = ev["after"]


def fold(events: Iterable[dict[str, Any]], base_id: str | None) -> LabelState:
    state = LabelState()
    for ev in events:
        target_base = (ev.get("target") or {}).get("base_id")
        problem = (
            f"event belongs to review base {target_base}"
            if target_base != base_id
            else check(state, ev)
        )
        if problem:
            state.conflicts.append((ev.get("id"), problem))
        else:
            apply(state, ev)
    return state


class LabelReview:
    """Reads and writes labels for the session a ``ReviewSession`` has open.

    Writing needs that review to be open for writing: it holds the lock."""

    def __init__(self, review: ReviewSession, clock: Clock):
        self.review = review
        self.clock = clock
        self.path = corrections_dir(review.vault) / LABELS_FILE
        #: A run shown without taking effect (a pilot). Nothing can be written meanwhile.
        self.previewing: str | None = None
        self.reload()

    # -- loading ------------------------------------------------------------------------

    def reload(self) -> None:
        read: JournalRead = read_jsonl(self.path)
        self.journal_report = read
        self.events = read.records
        base = self.review.base
        self.state = fold(self.events, base.id if base else None)
        seqs = [e["seq"] for e in self.events if isinstance(e.get("seq"), int)]
        self._max_seq = max([self.state.revision, *seqs])
        self.reload_runs()

    def reload_runs(self) -> None:
        self.runs = list_runs(self.review.vault)
        self._load_run()

    def usable_runs(self) -> list[dict[str, Any]]:
        """Runs that may provide labels: not pilots, same line base, some results."""
        base_id = self.review.base.id if self.review.base else None
        return [
            m
            for m in self.runs
            if m.get("purpose") == "labels"
            and m["input"]["review_base_id"] == base_id
            and any(w["status"] == "done" for w in m["windows"])
        ]

    @property
    def run(self) -> dict[str, Any] | None:
        """The run whose labels are in effect."""
        if self.previewing is not None:
            return next((m for m in self.runs if m["id"] == self.previewing), None)
        usable = self.usable_runs()
        chosen = next((m for m in usable if m["id"] == self.state.chosen_run), None)
        if chosen is not None:  # a chosen run that was deleted leaves the newest
            return chosen
        return next((m for m in reversed(usable) if m["status"] == "completed"), None)

    def preview(self, run_id: str | None) -> None:
        """Show a run's own labels, human ones hidden, without any effect."""
        self.previewing = run_id
        self._load_run()

    def _load_run(self) -> None:
        self.model: dict[str, ModelLabel] = {}
        self.exchange_info: dict[ExchangeKey, dict[str, Any]] = {}
        self.roles: dict[str, str] = {}
        self._withheld: set[str] = set()
        meta = self.run
        self.run_id = meta["id"] if meta else None
        if meta is None:
            return
        self._withheld = set(meta["input"]["withheld_line_ids"])
        self.roles = {s["participant_id"]: s["role"] for s in meta["input"]["seats"]}
        for window, result in load_results(self.review.vault, meta["id"]):
            for e in result["exchanges"]:
                self.exchange_info[ExchangeKey(window, e["number"])] = e
            for x in result["lines"]:
                self.model[x["line_id"]] = ModelLabel(
                    tuple(LabelSet.from_dict(s) for s in x["sets"]),
                    x["text_sha256"],
                    ExchangeKey(window, x["exchange"]),
                )

    # -- reading ------------------------------------------------------------------------

    @property
    def revision(self) -> int:
        return self.state.revision

    def lines(self) -> list[EffectiveLine]:
        return self.review.lines(include_excluded=False)

    def label(self, line: EffectiveLine) -> LineLabel:
        model = self.model.get(line.id)
        human = self.state.human.get(line.id) if self.previewing is None else None
        if human is not None:
            sets = tuple(LabelSet.from_dict(s) for s in human["sets"])
            origin, sha = human["origin"], human["text_sha256"]
        elif model is not None:
            sets, origin, sha = model.sets, "model", model.text_sha256
        else:
            withheld = line.id in self._withheld
            return LineLabel(line.id, "withheld" if withheld else "unlabelled", None)
        stale = sha != text_hash(line.text)
        why: list[Reason] = []
        if stale:
            why.append(Reason(DOUBT, "the text changed since it was labelled"))
        if human is None:  # a person has already judged the others
            why += reasons(sets, self.roles.get(line.participant_id, "unknown"))
        why.sort(key=lambda r: r.rank)
        return LineLabel(line.id, "labelled", origin, sets, stale, model, tuple(why))

    def labels(self) -> dict[str, LineLabel]:
        return {x.id: self.label(x) for x in self.lines()}

    def exchanges(self) -> list[ExchangeView]:
        """Exchanges in time order of their first line, then the lines without one."""
        members: dict[ExchangeKey, list[str]] = {}
        loose: list[str] = []
        for line in self.lines():
            m = self.model.get(line.id)
            if m is None:
                loose.append(line.id)
            else:
                members.setdefault(m.exchange, []).append(line.id)
        out = []
        for key, ids in members.items():
            info = self.exchange_info.get(key, {})
            out.append(
                ExchangeView(
                    key,
                    info.get("what") or "(no description)",
                    info.get("outcome") or "unclear",
                    info.get("doubt"),
                    tuple(ids),
                )
            )
        if loose:
            text = "Lines without model labels" if self.run else "No classification yet"
            out.append(ExchangeView(ExchangeKey("", None), text, "none", None, tuple(loose)))
        return out

    def history(self, line_id: str) -> list[dict[str, Any]]:
        return [e for e in self.state.applied if (e.get("target") or {}).get("line_id") == line_id]

    # -- writing ------------------------------------------------------------------------

    def set_labels(
        self,
        line_id: str,
        sets: Sequence[LabelSet],
        author: str,
        *,
        reason: str | None = None,
    ) -> str | None:
        line = self._line(line_id)
        if tuple(sets) == self.label(line).sets and line_id in self.state.human:
            return None
        return self._write([self._line_event("set", line, sets, "corrected", author, reason)])

    def set_dimension(
        self,
        line_ids: Iterable[str],
        name: str,
        value: Any,
        author: str,
        *,
        part: int | None = None,
        reason: str | None = None,
    ) -> str | None:
        """Change one dimension of several lines (of one part, or of every part)."""
        if name == "topic":
            value = tuple(value)
            if not value or any(t not in TOPICS for t in value):
                raise ReviewError("choose at least one known topic")
        elif name == "garbled":
            value = bool(value)
        elif name not in DIMENSIONS or value not in DIMENSIONS[name]:
            raise ReviewError(f"unknown label {name}={value!r}")
        events = []
        for line_id in dict.fromkeys(line_ids):
            line = self._line(line_id)
            before = self._current_sets(line)
            after = tuple(
                _human_value(s, name, value) if part is None or i == part else s
                for i, s in enumerate(before)
            )
            if after != before or self.label(line).origin is None:
                events.append(self._line_event("set", line, after, "corrected", author, reason))
        return self._write(events)

    def accept(self, line_ids: Iterable[str], author: str) -> str | None:
        """Confirm the labels shown for these lines (an exchange, usually)."""
        events = []
        for line_id in dict.fromkeys(line_ids):
            line = self._line(line_id)
            label = self.label(line)
            if label.status != "labelled" or (label.origin != "model" and not label.stale):
                continue
            origin = "corrected" if label.origin == "corrected" else "accepted"
            events.append(
                self._line_event("accept", line, self._current_sets(line), origin, author, None)
            )
        return self._write(events)

    def use_run(self, run_id: str | None, author: str) -> str | None:
        """Take labels from this run (None: always the newest completed one)."""
        if run_id == self.state.chosen_run:
            return None
        if run_id is not None and run_id not in {m["id"] for m in self.usable_runs()}:
            raise ReviewError("that run cannot provide labels for this transcript")
        ev = self._event("use_run", {}, self.state.chosen_run, run_id, author)
        batch = self._write([ev])
        self._load_run()
        return batch

    def undo_last(self, author: str, line_id: str | None = None) -> list[str] | None:
        """Undo the most recent batch still in effect (of one line, if given).
        Returns the line ids it changed, or None if there is nothing to undo."""
        undone = {e["reverts"] for e in self.state.applied if e.get("reverts")}
        for e in reversed(self.state.applied):
            if e["kind"] == "undo" or e["id"] in undone:
                continue
            if line_id is not None and (e.get("target") or {}).get("line_id") != line_id:
                continue
            return self.undo_batch(e["batch_id"], author)
        return None

    def undo_batch(self, batch_id: str, author: str) -> list[str]:
        undone = {e["reverts"] for e in self.state.applied if e.get("reverts")}
        targets = [
            e
            for e in self.state.applied
            if e.get("batch_id") == batch_id and e["kind"] != "undo" and e["id"] not in undone
        ]
        if not targets:
            raise ReviewError("nothing in that batch is in effect")
        events = []
        for t in targets:
            target = {k: v for k, v in t["target"].items() if k == "line_id"}
            ev = self._event("undo", target, t["after"], t["before"], author)
            ev["reverts"] = t["id"]
            events.append(ev)
        self._write(events)
        self._load_run()
        return [e["target"]["line_id"] for e in events if "line_id" in e["target"]]

    def _line(self, line_id: str) -> EffectiveLine:
        if self.review.read_only:
            raise ReviewError("this review is open read-only")
        line = self.review.line(line_id)
        if line.hidden or line.excluded is not None:
            raise ReviewError("this line is not part of the transcript in effect")
        return line

    def _current_sets(self, line: EffectiveLine) -> tuple[LabelSet, ...]:
        label = self.label(line)
        if not label.sets:
            return (BLANK,)
        if label.stale:  # positions in the old text mean nothing in the new one
            return tuple(replace(s, span=None, unanchored=len(label.sets) > 1) for s in label.sets)
        return label.sets

    def _line_event(
        self,
        kind: str,
        line: EffectiveLine,
        sets: Sequence[LabelSet],
        origin: str,
        author: str,
        reason: str | None,
    ) -> dict[str, Any]:
        after: Human = {
            "origin": origin,
            "sets": [s.to_dict() for s in sets],
            "text_sha256": text_hash(line.text),
        }
        ev = self._event(kind, {"line_id": line.id}, self.state.human.get(line.id), after, author)
        model = self.model.get(line.id)
        ev["reason"] = reason
        ev["model_sets"] = [s.to_dict() for s in model.sets] if model else None
        return ev

    def _event(
        self, kind: str, target: dict[str, Any], before: Any, after: Any, author: str
    ) -> dict[str, Any]:
        author = (author or "").strip()
        if not author:
            raise ReviewError("labels need a reviewer name")
        base = self.review.base
        return {
            "schema_version": SCHEMA_VERSION,
            "id": new_id(),
            "seq": 0,  # assigned in _write
            "utc": iso_utc(self.clock.utc_now()),
            "author": author,
            "kind": kind,
            "target": target | {"base_id": base.id if base else None},
            "before": before,
            "after": after,
            "run_id": self.run_id,
            "transcript_revision": self.review.revision,
            "reason": None,
            "batch_id": None,
            "reverts": None,
        }

    def _write(self, events: list[dict[str, Any]]) -> str | None:
        """Check every event, then append each. Returns the batch id (None: no change)."""
        if not events:
            return None
        if self.previewing is not None:
            raise ReviewError("this is a preview; choose a classification to edit")
        if not self.review.writable:
            raise ReviewError("this review is open read-only")
        if self.review.base is None:
            raise ReviewError("classify the session first")
        batch = new_id()
        for i, e in enumerate(events, 1):
            e["seq"], e["batch_id"] = self._max_seq + i, batch
            problem = check(self.state, e)  # events of one batch touch different lines
            if problem:
                raise ReviewError(problem)
        for e in events:
            append_jsonl(self.path, e)
            self._max_seq = e["seq"]
            self.events.append(e)
            apply(self.state, e)
        return batch

    # -- the check sample ---------------------------------------------------------------

    def check_sample(self) -> list[str]:
        path = self._check_path()
        if path is None or not path.exists():
            return []
        return list(json.loads(path.read_text(encoding="utf-8"))["line_ids"])

    def _check_path(self) -> Path | None:
        return runs_dir(self.review.vault) / self.run_id / CHECK_FILE if self.run_id else None

    def create_check_sample(self, author: str, seed: int | None = None) -> list[str]:
        """Draw the checkpoint's lines once per run, from the model's own labels
        (docs/plans/phase-3.md §6): events, unreal actions, and low confidence."""
        path = self._check_path()
        if path is None:
            raise ReviewError("there is no classification to check")
        if path.exists():
            return self.check_sample()
        if not author.strip():
            raise ReviewError("the check sample needs a reviewer name")
        seed = random.SystemRandom().randrange(2**32) if seed is None else seed
        rng = random.Random(seed)  # noqa: S311 - reproducible sampling, not security
        pools: dict[str, list[str]] = {"event": [], "unreal": [], "low": []}
        for line in self.lines():
            m = self.model.get(line.id)
            if m is None:
                continue
            if any(s.asserts_event for s in m.sets):
                pools["event"].append(line.id)
            elif any(
                s.sincerity in ("joke", "sarcasm") or s.fiction in ("hypothetical", "abandoned")
                for s in m.sets
            ):
                pools["unreal"].append(line.id)
            elif any(s.confidence == "low" for s in m.sets):
                pools["low"].append(line.id)
        groups = {}
        for name, size in (
            ("event", CHECK_EVENTS),
            ("unreal", CHECK_UNREAL),
            ("low", CHECK_LOW),
        ):
            groups[name] = rng.sample(pools[name], min(size, len(pools[name])))
        order = {x.id: i for i, x in enumerate(self.lines())}
        ids = sorted((i for g in groups.values() for i in g), key=order.__getitem__)
        record = {
            "schema_version": 1,
            "run_id": self.run_id,
            "seed": seed,
            "created_utc": iso_utc(self.clock.utc_now()),
            "created_by": author.strip(),
            "groups": groups,
            "pool_sizes": {k: len(v) for k, v in pools.items()},
            "line_ids": ids,
        }
        write_new_file(path, (dumps(record) + "\n").encode("utf-8"))
        return ids

    def check_result(self) -> dict[str, Any] | None:
        """What the reviewer said about the sample. A *dangerous* error: the model says
        an event happens, the reviewer says it does not."""
        path = self._check_path()
        if path is None or not path.exists():
            return None
        sample = json.loads(path.read_text(encoding="utf-8"))
        out: dict[str, Any] = {"judged": 0, "total": len(sample["line_ids"]), "dangerous": 0}
        for name, ids in sample["groups"].items():
            judged = [i for i in ids if i in self.state.human]
            changed = dangerous = 0
            for i in judged:
                human = [LabelSet.from_dict(s) for s in self.state.human[i]["sets"]]
                model = self.model[i].sets if i in self.model else ()
                if [(s.mode, s.fiction, s.sincerity) for s in human] != [
                    (s.mode, s.fiction, s.sincerity) for s in model
                ]:
                    changed += 1
                if any(s.asserts_event for s in model) and not any(s.asserts_event for s in human):
                    dangerous += 1
            out[name] = {
                "lines": len(ids),
                "judged": len(judged),
                "changed": changed,
                "dangerous": dangerous,
            }
            out["judged"] += len(judged)
            out["dangerous"] += dangerous
        return out


def _human_value(s: LabelSet, name: str, value: Any) -> LabelSet:
    changed = replace(s, **{name: value})
    # A person's reading is not "unsure" unless they say so.
    return changed if name == "confidence" else replace(changed, confidence="high")


# -- projection -------------------------------------------------------------------------


def label_records(labels: LabelReview) -> list[dict[str, Any]]:
    """One record per line in effect, labelled or not. Nothing is filtered: each later
    skill selects what it needs."""
    out = []
    for line in labels.lines():
        x = labels.label(line)
        out.append(
            {
                "schema_version": SCHEMA_VERSION,
                "line_id": line.id,
                "base_line_id": line.base_line_id,
                "participant_id": line.participant_id,
                "start_offset_ns": line.start_offset_ns,
                "end_offset_ns": line.end_offset_ns,
                "text_sha256": text_hash(line.text),
                "status": x.status,
                "origin": x.origin,
                "stale": x.stale,
                "run_id": labels.run_id if x.model is not None else None,
                "exchange": (
                    {"window": x.model.exchange.window, "number": x.model.exchange.number}
                    if x.model is not None
                    else None
                ),
                "labels": [s.to_dict() | {"asserts_event": s.asserts_event} for s in x.sets],
                "attention": [{"rank": r.rank, "text": r.text} for r in x.reasons],
                "label_event_ids": [e["id"] for e in labels.history(line.id)],
            }
        )
    return out


def export_labels(labels: LabelReview, clock: Clock) -> Path:
    """Write ``transcript/labels.{jsonl,json}`` (rebuildable)."""
    if labels.previewing is not None:
        raise ReviewError("a preview cannot be exported")
    records = label_records(labels)
    out = labels.review.vault.root / "transcript"
    out.mkdir(exist_ok=True)
    path = out / "labels.jsonl"
    replace_file(path, "".join(dumps(r) + "\n" for r in records).encode("utf-8"))
    statuses = [r["status"] for r in records]
    summary = {
        "schema_version": SCHEMA_VERSION,
        "session_id": labels.review.vault.id,
        "run_id": labels.run_id,
        "transcript_revision": labels.review.revision,
        "label_revision": labels.revision,
        "generated_utc": iso_utc(clock.utc_now()),
        "line_count": len(records),
        "by_status": {s: statuses.count(s) for s in sorted(set(statuses))},
        "stale": sum(1 for r in records if r["stale"]),
        "corrected": sum(1 for r in records if r["origin"] == "corrected"),
        "accepted": sum(1 for r in records if r["origin"] == "accepted"),
        "conflicts": [{"event_id": i, "reason": r} for i, r in labels.state.conflicts],
    }
    replace_file(out / "labels.json", (dumps(summary) + "\n").encode("utf-8"))
    return path


def export_session_labels(vault: SessionVault, clock: Clock) -> Path | None:
    """Write the projection outside the window (after a command-line run)."""
    try:
        with ReviewSession(vault, clock, write=False) as review:
            return export_labels(LabelReview(review, clock), clock)
    except (ReviewError, OSError):
        return None
