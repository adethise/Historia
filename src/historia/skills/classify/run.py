"""Classification runs: call the model window by window, keep everything (ADR 0015).

Layout, under ``<session>/derived/classify-discourse/<run>/``::

    run.json                       provenance, status, totals (replaced as the run goes)
    windows/w001/input.json        line IDs, text hashes, the exact user prompt
    windows/w001/attempt-1.json    the raw answer or the provider error; written first
    windows/w001/attempt-1.check.json   what validation said about it
    windows/w001/result.json       validated labels; only when an answer was accepted
    system.txt                     the exact system prompt

Rules:

- Nothing outside the run's folder is written: no audio, STT output, review or manifest.
- The session lock is held, so a run never overlaps recording, transcription, deletion,
  or another run. The review is read without its lock.
- A window that fails contributes no labels. A run that is not ``completed`` takes no
  effect unless a person chooses it (``labels.py``).
- Resuming a run redoes only the windows without a result, and only if the input is
  byte-identical to what the run recorded (same text, consent, names and seats).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.review.base import BaseError
from historia.review.glossary import Glossary
from historia.review.session import ReviewError, ReviewSession
from historia.skills import table, text_consent
from historia.skills.classify import SKILL_ID, SKILL_VERSION
from historia.skills.classify import schema as S
from historia.skills.classify.prompt import (
    GlossaryTerm,
    Seat,
    prompt_sha256,
    render_system,
    render_window,
)
from historia.skills.classify.source import glossary_terms, source_lines
from historia.skills.classify.validate import OutputInvalid, WindowResult, validate
from historia.skills.classify.windows import (
    SourceLine,
    Window,
    WindowParams,
    plan_windows,
    text_hash,
)
from historia.skills.provider import ModelProvider, ModelRequest, ProviderError, Usage
from historia.storage.atomic import replace_file, write_new_file
from historia.storage.chronicle import Chronicle
from historia.storage.journal import dumps
from historia.storage.lock import SessionLock
from historia.storage.vault import SessionVault

log = logging.getLogger(__name__)

DERIVED_DIR = "derived"
SCHEMA_VERSION = 1
MAX_ATTEMPTS = 2
DEFAULT_WORKERS = 4
DEFAULT_EFFORT = "medium"
DEFAULT_MAX_TOKENS = 32_000
DEFAULT_MAX_COST_USD = 20.0
RESUMABLE = ("incomplete", "cancelled", "abandoned", "failed")


class ClassifyError(Exception):
    """The run could not start; nothing was sent and nothing was written."""


@dataclass(frozen=True)
class RunOptions:
    model: str
    effort: str = DEFAULT_EFFORT
    max_output_tokens: int = DEFAULT_MAX_TOKENS
    windows: WindowParams = field(default_factory=WindowParams)
    workers: int = DEFAULT_WORKERS
    max_cost_usd: float = DEFAULT_MAX_COST_USD
    #: Classify only these windows (1-based), as a pilot that never takes effect.
    pilot: tuple[int, ...] = ()


@dataclass
class RunReport:
    run_id: str
    status: str
    windows: int = 0
    done: int = 0
    failed: list[str] = field(default_factory=list)
    lines: int = 0
    withheld: int = 0
    warnings: int = 0
    usage: Usage = field(default_factory=Usage)
    cost_usd: float | None = None
    error: str | None = None


@dataclass(frozen=True)
class RunProgress:
    done: int
    total: int
    cost_usd: float | None
    failed: int = 0
    elapsed_s: float = 0.0
    started_at: int = 0  # windows already done when this process started

    @property
    def fraction(self) -> float:
        return self.done / max(1, self.total)

    @property
    def eta_s(self) -> float | None:
        """Seconds left, from this process's own pace (None before the first window)."""
        done_here = self.done - self.started_at
        if done_here <= 0:
            return None
        return self.elapsed_s / done_here * (self.total - self.done)


@dataclass(frozen=True)
class Prepared:
    """Everything that would be sent, computed without sending it."""

    base_id: str
    stt_run_id: str
    revision: int
    journal_sha256: str | None
    lines: list[SourceLine]
    agreed: frozenset[str]
    seats: list[Seat]
    terms: list[GlossaryTerm]
    glossary_revision: int | None
    system: str
    windows: list[Window]
    prompts: list[str]

    @property
    def withheld(self) -> list[SourceLine]:
        return [x for x in self.lines if x.withheld]

    def prompt_hashes(self) -> list[str]:
        return [text_hash(p) for p in self.prompts]


def runs_dir(vault: SessionVault) -> Path:
    return vault.root / DERIVED_DIR / SKILL_ID


# -- preparing --------------------------------------------------------------------------


def prepare(
    chronicle: Chronicle,
    vault: SessionVault,
    clock: Clock,
    provider_name: str,
    params: WindowParams,
    *,
    glossary: Glossary | None = None,
    author: str = "",
    seats: list[Seat] | None = None,
    terms: list[GlossaryTerm] | None = None,
    glossary_revision: int | None = None,
    off_machine: bool = True,
) -> Prepared:
    """Build the input from the review in effect. ``seats`` and ``terms`` are given when
    resuming, so that a run keeps the context it started with.

    ``off_machine``: the provider sends text off this computer, so only the lines of
    people who agreed are used (ADR 0015). A local model processes the transcript on
    this computer, as transcription does, so every line is used (ADR 0016)."""
    try:
        review = ReviewSession(vault, clock, write=False)
        try:
            if review.base is None:
                # Labels need lines that can no longer move: freeze them first.
                review.close()
                with ReviewSession(vault, clock) as writer:
                    writer.ensure_base(author)
                review = ReviewSession(vault, clock, write=False)
            assert review.base is not None
            if off_machine:
                agreed = frozenset(text_consent.agreed(vault, provider_name))
            else:
                agreed = frozenset(p["id"] for p in review.participants())
            lines = source_lines(review, set(agreed))
            manifest, base_id = review.manifest, review.base.id
            revision, stt_run_id = review.revision, review.stt_run_id
            journal = review.journal.path
        finally:
            review.close()
    except (BaseError, ReviewError, OSError) as e:
        raise ClassifyError(str(e)) from e
    if not any(not x.withheld for x in lines):
        raise ClassifyError(
            "nobody in this session has agreed to send transcript text to the model provider"
            if lines
            else "this session has no transcript lines to classify"
        )
    if seats is None:
        seats = table.seats(manifest, table.load_roles(chronicle), set(agreed))
    if terms is None:
        terms = glossary_terms(glossary)
        glossary_revision = glossary.revision if glossary is not None else None
    windows = plan_windows(lines, params)
    rec = manifest.get("recording_started_offset_ns") or 0
    return Prepared(
        base_id=base_id,
        stt_run_id=stt_run_id,
        revision=revision,
        journal_sha256=(
            hashlib.sha256(journal.read_bytes()).hexdigest() if journal.exists() else None
        ),
        lines=lines,
        agreed=agreed,
        seats=seats,
        terms=terms,
        glossary_revision=glossary_revision,
        system=render_system(seats, terms),
        windows=windows,
        prompts=[render_window(w, seats, rec) for w in windows],
    )


#: Rough sizes for the estimate shown before a run; a run records what it really used.
CHARS_PER_TOKEN = 2.8
OUT_PER_LINE, OUT_PER_WINDOW = 65, 3500  # labels; descriptions and thinking


def estimate(prepared: Prepared, windows: Sequence[int] = ()) -> Usage:
    """A rough guess of a run's usage, from text sizes only."""
    chosen = [
        (w, p)
        for w, p in zip(prepared.windows, prepared.prompts, strict=True)
        if not windows or w.index in windows
    ]
    system = int(len(prepared.system) / CHARS_PER_TOKEN)
    return Usage(
        input_tokens=int(sum(len(p) for _, p in chosen) / CHARS_PER_TOKEN),
        output_tokens=sum(len(w.target_ids) for w, _ in chosen) * OUT_PER_LINE
        + len(chosen) * OUT_PER_WINDOW,
        cache_read_tokens=system * max(0, len(chosen) - 1),
        cache_write_tokens=system if chosen else 0,
    )


# -- running ----------------------------------------------------------------------------


def _json_bytes(obj: Any) -> bytes:
    return (dumps(obj) + "\n").encode("utf-8")


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


class _Run:
    """One run folder. ``run.json`` is written by the coordinating thread only; each
    window folder by the one thread that works on that window."""

    def __init__(self, root: Path, meta: dict[str, Any], provider: ModelProvider, clock: Clock):
        self.root = root
        self.meta = meta
        self.provider = provider
        self.clock = clock
        self.stop = threading.Event()
        self.fatal: str | None = None

    def now(self) -> str:
        return iso_utc(self.clock.utc_now())

    def save(self) -> None:
        replace_file(self.root / "run.json", _json_bytes(self.meta))

    def window_dir(self, name: str) -> Path:
        return self.root / "windows" / name

    def write_input(self, window: Window, prompt: str, system_sha256: str) -> None:
        d = self.window_dir(window.name)
        d.mkdir(parents=True, exist_ok=True)
        path = d / "input.json"
        if path.exists():
            return
        write_new_file(
            path,
            _json_bytes(
                {
                    "window": window.name,
                    "targets": [
                        {"line_id": r.id, "text_sha256": text_hash(r.text)} for r in window.targets
                    ],
                    "context_line_ids": [r.id for r in window.context],
                    "system_sha256": system_sha256,
                    "prompt_sha256": text_hash(prompt),
                    "prompt": prompt,
                }
            ),
        )

    def work(self, window: Window, prompt: str, request: ModelRequest) -> dict[str, Any]:
        """Try one window; returns its summary. Never raises for a model's mistakes."""
        d = self.window_dir(window.name)
        usage, cost = Usage(), 0.0
        errors: list[str] = []
        attempts = 0
        max_tokens = request.max_output_tokens
        while attempts < MAX_ATTEMPTS and not self.stop.is_set():
            attempts += 1
            n = 1 + sum(1 for _ in d.glob("attempt-*.check.json"))
            while (d / f"attempt-{n}.json").exists():  # an attempt a crash left unchecked
                n += 1
            attempt: dict[str, Any] = {
                "attempt": n,
                "started_utc": self.now(),
                "model_requested": request.model,
                "max_output_tokens": max_tokens,
            }
            started = time.monotonic()
            response = None
            error: ProviderError | None = None
            try:
                response = self.provider.complete(
                    ModelRequest(
                        request.system,
                        prompt,
                        window_schema(self.provider, window, request.schema),
                        request.model,
                        request.effort,
                        max_tokens,
                        attempt=n,
                    )
                )
            except ProviderError as e:
                error = e
            attempt["ended_utc"] = self.now()
            attempt["duration_s"] = round(time.monotonic() - started, 3)
            if response is not None:
                usage += response.usage
                cost += self.provider.cost_usd(request.model, response.usage) or 0.0
                attempt["response"] = {
                    "text": response.text,
                    "stop_reason": response.stop_reason,
                    "model": response.model,
                    "request_id": response.request_id,
                    "usage": response.usage.to_dict(),
                    "raw": response.raw,
                }
            else:
                assert error is not None
                attempt["error"] = {
                    "kind": error.kind,
                    "message": str(error),
                    "request_id": error.request_id,
                }
            write_new_file(d / f"attempt-{n}.json", _json_bytes(attempt))  # before parsing

            result: WindowResult | None = None
            if error is not None:
                errors = [f"provider error ({error.kind}): {error}"]
                if error.fatal:
                    self.fatal = str(error)
                    self.stop.set()
            else:
                assert response is not None
                if response.stop_reason != "end":
                    errors = [f"the answer stopped early: {response.stop_reason}"]
                elif not response.model.startswith(request.model):
                    errors = [f"answered by another model: {response.model}"]
                else:
                    try:
                        result = validate(response.text, window)
                    except OutputInvalid as e:
                        errors = e.errors
            write_new_file(
                d / f"attempt-{n}.check.json",
                _json_bytes(
                    {
                        "attempt": n,
                        "accepted": result is not None,
                        "errors": [] if result else errors,
                        "warnings": result.warnings if result else [],
                    }
                ),
            )
            if result is not None:
                write_new_file(d / "result.json", _json_bytes({"attempt": n, **result.to_dict()}))
                return self._summary("done", attempts, usage, cost, [], len(result.warnings))
            if error is not None and not error.retryable:
                break
            if response is not None and response.stop_reason == "refusal":
                break
            if response is not None and response.stop_reason == "max_tokens":
                max_tokens *= 2
        log.warning("classification window %s failed: %s", window.name, _safe(errors))
        return self._summary("failed", attempts, usage, cost, errors, 0)

    @staticmethod
    def _summary(
        status: str, attempts: int, usage: Usage, cost: float, errors: list[str], warnings: int
    ) -> dict[str, Any]:
        return {
            "status": status,
            "attempts": attempts,
            "usage": usage.to_dict(),
            "cost_usd": cost,
            "errors": errors[:10],
            "warnings": warnings,
        }


def _safe(errors: list[str]) -> str:
    return "; ".join(errors[:2])[:200]  # validation errors name fields and numbers only


def classify_session(
    chronicle: Chronicle,
    session_id: str,
    provider: ModelProvider,
    clock: Clock,
    options: RunOptions,
    *,
    author: str,
    glossary: Glossary | None = None,
    resume: str | None = None,
    progress: Callable[[RunProgress], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    lock_timeout: float = 3.0,
) -> RunReport:
    author = author.strip()
    if not author:
        raise ClassifyError("a classification run needs the name of the person starting it")
    vault = chronicle.open_session_vault(session_id)
    lock = SessionLock(vault.root)
    if not lock.try_acquire(timeout=lock_timeout):
        raise ClassifyError("session is in use (recording, transcription, or another run)")
    try:
        _mark_abandoned(vault, clock)
        if resume is not None:
            run, prepared, options = _resume(
                chronicle, vault, clock, provider, resume, author, options
            )
        else:
            run, prepared = _start(chronicle, vault, clock, provider, options, author, glossary)
        return _execute(run, prepared, options, progress, cancelled)
    finally:
        lock.release()


def off_machine(provider: ModelProvider) -> bool:
    """Whether the provider sends text off this computer; unknown counts as yes."""
    return getattr(provider, "off_machine", True) is not False


def window_schema(
    provider: ModelProvider, window: Window, base: dict[str, Any]
) -> dict[str, Any]:
    """The schema naming the window's target lines, for a provider that enforces it."""
    if getattr(provider, "exact_schema", False) is True:
        return S.output_schema(window.target_numbers())
    return base


def _mark_abandoned(vault: SessionVault, clock: Clock) -> None:
    """The session lock is held, so a run still ``running`` lost its process."""
    for meta in list_runs(vault):
        if meta["status"] == "running":
            meta |= {"status": "abandoned", "ended_utc": iso_utc(clock.utc_now())}
            replace_file(runs_dir(vault) / meta["id"] / "run.json", _json_bytes(meta))


def _start(
    chronicle: Chronicle,
    vault: SessionVault,
    clock: Clock,
    provider: ModelProvider,
    options: RunOptions,
    author: str,
    glossary: Glossary | None,
) -> tuple[_Run, Prepared]:
    prepared = prepare(
        chronicle,
        vault,
        clock,
        provider.name,
        options.windows,
        glossary=glossary,
        author=author,
        off_machine=off_machine(provider),
    )
    wanted = set(options.pilot) or {w.index for w in prepared.windows}
    unknown = wanted - {w.index for w in prepared.windows}
    if unknown:
        raise ClassifyError(
            f"no window {min(unknown)}: this session has {len(prepared.windows)} window(s)"
        )
    run_id = new_id()
    root = runs_dir(vault) / run_id
    root.mkdir(parents=True)
    now = iso_utc(clock.utc_now())
    meta: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "id": run_id,
        "number": 1 + max((m["number"] for m in list_runs(vault)), default=0),
        "session_id": vault.id,
        "skill": {
            "id": SKILL_ID,
            "version": SKILL_VERSION,
            "prompt_sha256": prompt_sha256(),
            "output_schema_version": S.SCHEMA_VERSION,
            "output_schema_sha256": S.schema_sha256(),
        },
        "purpose": "pilot" if options.pilot else "labels",
        "started_by": author,
        "started_utc": now,
        "ended_utc": None,
        "status": "running",
        "error": None,
        "input": {
            "review_base_id": prepared.base_id,
            "stt_run_id": prepared.stt_run_id,
            "transcript_revision": prepared.revision,
            "journal_sha256": prepared.journal_sha256,
            "line_count": len(prepared.lines),
            "system_sha256": text_hash(prepared.system),
            "text_left_the_computer": off_machine(provider),
            "agreed_participant_ids": sorted(prepared.agreed),
            "withheld_line_ids": [x.id for x in prepared.withheld],
            "seats": [
                {
                    "participant_id": s.participant_id,
                    "role": s.role,
                    "characters": list(s.characters),
                }
                for s in prepared.seats
            ],
            "glossary_revision": prepared.glossary_revision,
            "glossary_terms": [
                {"canonical": t.canonical, "heard_as": list(t.heard_as)} for t in prepared.terms
            ],
        },
        "provider": provider.describe(),
        "model": options.model,
        "parameters": {
            "effort": options.effort,
            "max_output_tokens": options.max_output_tokens,
            "windows": options.windows.to_dict(),
            "workers": options.workers,
            "max_cost_usd": options.max_cost_usd,
        },
        "windows": [
            {
                "name": w.name,
                "targets": len(w.target_ids),
                "prompt_sha256": h,
                "status": "pending" if w.index in wanted else "not_in_pilot",
            }
            for w, h in zip(prepared.windows, prepared.prompt_hashes(), strict=True)
        ],
        "usage": Usage().to_dict(),
        "cost_usd": None,
    }
    run = _Run(root, meta, provider, clock)
    write_new_file(root / "system.txt", prepared.system.encode("utf-8"))
    run.save()
    return run, prepared


def _resume(
    chronicle: Chronicle,
    vault: SessionVault,
    clock: Clock,
    provider: ModelProvider,
    run_id: str,
    author: str,
    options: RunOptions,
) -> tuple[_Run, Prepared, RunOptions]:
    meta = next((m for m in list_runs(vault) if m["id"] == run_id), None)
    if meta is None:
        raise ClassifyError("no such classification run")
    if meta["status"] not in RESUMABLE:
        raise ClassifyError(f"this run is {meta['status']}; there is nothing to retry")
    if meta["provider"].get("provider") != provider.name:
        raise ClassifyError("this run used another provider; start a new run")
    if options.model and options.model != meta["model"]:
        raise ClassifyError(
            f"this run used the model {meta['model']}; choose it again to complete the run"
        )
    skill = meta["skill"]
    if (skill["prompt_sha256"], skill["output_schema_sha256"]) != (
        prompt_sha256(),
        S.schema_sha256(),
    ):
        raise ClassifyError("the skill changed since this run; start a new run")
    params = WindowParams(**meta["parameters"]["windows"])
    given = meta["input"]
    prepared = prepare(
        chronicle,
        vault,
        clock,
        provider.name,
        params,
        author=author,
        seats=[
            Seat(s["participant_id"], s["role"], tuple(s["characters"])) for s in given["seats"]
        ],
        terms=[GlossaryTerm(t["canonical"], tuple(t["heard_as"])) for t in given["glossary_terms"]],
        glossary_revision=given["glossary_revision"],
        off_machine=off_machine(provider),
    )
    same = (
        text_hash(prepared.system) == given["system_sha256"]
        and sorted(prepared.agreed) == given["agreed_participant_ids"]
        and prepared.prompt_hashes() == [w["prompt_sha256"] for w in meta["windows"]]
    )
    if not same:
        raise ClassifyError(
            "the transcript or the agreements changed since this run; start a new run"
        )
    meta |= {"status": "running", "ended_utc": None, "error": None}
    meta.setdefault("resumed", []).append({"utc": iso_utc(clock.utc_now()), "by": author})
    run = _Run(runs_dir(vault) / run_id, meta, provider, clock)
    for w in meta["windows"]:  # results on disk are the truth, not a summary a crash cut
        if w["status"] == "not_in_pilot":
            continue
        done = (run.window_dir(w["name"]) / "result.json").exists()
        w["status"] = "done" if done else "pending"
    run.save()
    p = meta["parameters"]
    return (
        run,
        prepared,
        RunOptions(
            model=meta["model"],
            effort=p["effort"],
            max_output_tokens=p["max_output_tokens"],
            windows=params,
            workers=options.workers,
            max_cost_usd=options.max_cost_usd,
        ),
    )


def _execute(
    run: _Run,
    prepared: Prepared,
    options: RunOptions,
    progress: Callable[[RunProgress], None] | None,
    cancelled: Callable[[], bool] | None,
) -> RunReport:
    meta = run.meta
    entries = {w["name"]: w for w in meta["windows"]}
    todo = [
        (w, p)
        for w, p in zip(prepared.windows, prepared.prompts, strict=True)
        if entries[w.name]["status"] == "pending"
    ]
    total = sum(1 for w in entries.values() if w["status"] != "not_in_pilot")
    request = ModelRequest(
        prepared.system,
        "",
        S.output_schema(),
        options.model,
        options.effort,
        options.max_output_tokens,
    )
    system_sha = text_hash(prepared.system)
    priced = run.provider.cost_usd(options.model, Usage()) is not None
    state: dict[str, Any] = {
        "usage": Usage.from_dict(meta.get("usage")),
        "cost": float(meta.get("cost_usd") or 0.0),
        "stop": None,
    }

    started = time.monotonic()
    already = sum(1 for w in entries.values() if w["status"] in ("done", "failed"))

    def report() -> None:
        if progress is not None:
            done = sum(1 for w in entries.values() if w["status"] == "done")
            failed = sum(1 for w in entries.values() if w["status"] == "failed")
            progress(
                RunProgress(
                    done + failed,
                    total,
                    state["cost"] if priced else None,
                    failed,
                    time.monotonic() - started,
                    already,
                )
            )

    def stop_reason() -> str | None:
        if state["stop"] is not None:
            return state["stop"]
        if cancelled is not None and cancelled():
            state["stop"] = "cancelled"
        elif priced and state["cost"] >= options.max_cost_usd:
            state["stop"] = "cost"
        elif run.fatal is not None:
            state["stop"] = "fatal"
        return state["stop"]

    def finish_window(name: str, summary: dict[str, Any]) -> None:
        state["usage"] += Usage.from_dict(summary["usage"])
        state["cost"] += summary["cost_usd"]
        entries[name].update(
            {
                "status": summary["status"],
                "attempts": entries[name].get("attempts", 0) + summary["attempts"],
                "errors": summary["errors"],
                "warnings": summary["warnings"],
            }
        )
        meta["usage"] = state["usage"].to_dict()
        meta["cost_usd"] = round(state["cost"], 6) if priced else None
        run.save()
        report()

    def task(window: Window, prompt: str) -> dict[str, Any]:
        run.write_input(window, prompt, system_sha)
        return run.work(window, prompt, request)

    report()
    queue = list(todo)
    try:
        # The first window alone fills the provider's cache for the shared prompt.
        if queue and stop_reason() is None:
            window, prompt = queue.pop(0)
            finish_window(window.name, task(window, prompt))
        with ThreadPoolExecutor(max_workers=max(1, options.workers)) as pool:
            running: dict[Future[dict[str, Any]], str] = {}
            try:
                while running or (queue and stop_reason() is None):
                    while queue and len(running) < options.workers and stop_reason() is None:
                        window, prompt = queue.pop(0)
                        running[pool.submit(task, window, prompt)] = window.name
                    if not running:
                        break
                    finished, _ = wait(running, timeout=1.0, return_when=FIRST_COMPLETED)
                    for f in finished:
                        finish_window(running.pop(f), f.result())
            except BaseException:
                run.stop.set()  # let workers stop after the call they are in
                raise
    except KeyboardInterrupt:
        state["stop"] = "cancelled"
    except OSError as e:
        state["stop"] = "disk"
        meta["error"] = f"could not write: {type(e).__name__}"
    stop_reason()
    done = [w for w in entries.values() if w["status"] == "done"]
    failed = [w["name"] for w in entries.values() if w["status"] == "failed"]
    if len(done) == total:
        meta["status"] = "completed"
    elif state["stop"] == "cancelled":
        meta["status"] = "cancelled"
    elif not done:
        meta["status"] = "failed"
    else:
        meta["status"] = "incomplete"
    if meta["status"] != "completed" and meta.get("error") is None:
        meta["error"] = {
            "fatal": run.fatal,
            "cost": f"stopped at the cost limit of ${options.max_cost_usd:.2f}",
            "cancelled": "cancelled",
        }.get(state["stop"] or "", f"{len(failed)} window(s) failed")
    meta["ended_utc"] = run.now()
    run.save()
    log.info("classification run %s: %s", meta["id"], meta["status"])
    return RunReport(
        run_id=meta["id"],
        status=meta["status"],
        windows=total,
        done=len(done),
        failed=failed,
        lines=sum(w["targets"] for w in done),
        withheld=len(prepared.withheld),
        warnings=sum(w.get("warnings", 0) for w in done),
        usage=state["usage"],
        cost_usd=meta["cost_usd"],
        error=meta["error"],
    )


# -- reading runs -----------------------------------------------------------------------


def list_runs(vault: SessionVault) -> list[dict[str, Any]]:
    """``run.json`` of every run, in the order they were started (their number, not the
    clock, which can be set back). Unreadable ones are skipped."""
    out = []
    root = runs_dir(vault)
    for d in sorted(root.iterdir()) if root.exists() else []:
        try:
            out.append(_read(d / "run.json"))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda m: m["number"])


def load_results(vault: SessionVault, run_id: str) -> list[tuple[str, dict[str, Any]]]:
    """``(window name, result)`` of every accepted window of a run, in window order."""
    out = []
    for d in sorted((runs_dir(vault) / run_id / "windows").glob("w*")):
        path = d / "result.json"
        if path.is_file():
            out.append((d.name, _read(path)))
    return out
