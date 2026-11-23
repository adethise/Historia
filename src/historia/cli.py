"""Headless command line: token setup, Chronicles, Discord checks, and recording.

The GUI (increment 11) drives the same engine; this CLI proves recording does not
depend on it and serves scripted tests.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import threading
from pathlib import Path

from historia.capture.discord import DiscordService, default_sidecar_command
from historia.capture.sidecar import SidecarError
from historia.core.clock import SystemClock
from historia.core.models import ConsentState
from historia.core.state import SessionState
from historia.logs import setup_logging
from historia.recording.recovery import recover_all, sessions_needing_recovery
from historia.recording.runner import SessionRunner
from historia.recording.session import RecordingSession, SessionError, SessionStatus
from historia.secrets_store import clear_token, get_token, set_token
from historia.storage.chronicle import Chronicle, ChronicleError

#: Development/testing override: a JSON list used instead of ``node sidecar/src/main.mjs``.
SIDECAR_ENV = "HISTORIA_SIDECAR_COMMAND"

_print_lock = threading.Lock()


def say(*parts: object) -> None:
    with _print_lock:
        print(*parts, flush=True)


def sidecar_command() -> list[str]:
    override = os.environ.get(SIDECAR_ENV)
    return json.loads(override) if override else default_sidecar_command()


def ask(prompt: str) -> str:
    return input(prompt).strip()


def choose(label: str, items: list[tuple[str, str]], given: str | None) -> str:
    if given:
        return given
    if not items:
        raise SystemExit(f"no {label} available")
    for i, (_, name) in enumerate(items, 1):
        say(f"  {i}. {name}")
    while True:
        answer = ask(f"Choose a {label} [1-{len(items)}]: ")
        if answer.isdigit() and 1 <= int(answer) <= len(items):
            return items[int(answer) - 1][0]


# -- commands ---------------------------------------------------------------------------


def cmd_token(args: argparse.Namespace) -> int:
    if args.action == "set":
        token = getpass.getpass("Paste the bot token (input hidden): ")
        set_token(token)
        say("Token saved to Windows Credential Manager.")
    elif args.action == "clear":
        clear_token()
        say("Token removed.")
    else:
        say("A token is stored." if get_token() else "No token stored.")
    return 0


def cmd_chronicle(args: argparse.Namespace) -> int:
    c = Chronicle.create(Path(args.path), args.name, SystemClock())
    say(f"Created Chronicle '{c.name}' at {c.root}")
    return 0


def _connect() -> DiscordService:
    token = get_token()
    if not token:
        raise SystemExit("No bot token. Run:  historia token set")
    svc = DiscordService(command=sidecar_command())
    ident = svc.connect(token)
    say(f"Connected to Discord as {ident.username}.")
    return svc


def cmd_discord(args: argparse.Namespace) -> int:
    svc = _connect()
    try:
        assert svc.identity is not None
        say(f"Invite link: {svc.identity.invite_url}")
        for g in svc.list_guilds():
            say(f"{g.name}  (server {g.id})")
            for ch in svc.list_voice_channels(g.id):
                flag = "" if ch.can_connect else "  [no permission]"
                names = ", ".join(m.display_name for m in ch.members)
                say(f"    {ch.name}  (channel {ch.id}){flag}{'  - ' + names if names else ''}")
    finally:
        svc.close()
    return 0


def _roster_lines(status: SessionStatus) -> list[str]:
    lines = []
    for i, p in enumerate(status.participants, 1):
        where = "here" if p.present else "away"
        rec = "RECORDING" if p.recording else "not recorded"
        extra = f", {p.decrypt_failures} decrypt failures" if p.decrypt_failures else ""
        lines.append(f"  {i}. {p.display_name:<24} {p.consent.value:<10} {where:<5} {rec}{extra}")
    return lines


def cmd_recover(args: argparse.Namespace) -> int:
    try:
        chronicle = Chronicle.open(Path(args.chronicle))
    except ChronicleError as e:
        raise SystemExit(str(e)) from e
    reports = recover_all(chronicle, SystemClock())
    if not reports:
        say("No sessions need recovery.")
        return 0
    for r in reports:
        say(f"{r.title or r.session_id}: {r.previous_state} -> {r.new_state or r.previous_state}")
        if r.skipped:
            say(f"   skipped: {r.skipped}")
            continue
        say(
            f"   verified {r.verified} chunk(s); salvaged {len(r.salvaged)} "
            f"({r.recovered_samples / 48_000:.1f} s); adopted {len(r.adopted)}"
        )
        for path in r.failed:
            say(f"   CHECKSUM MISMATCH: {path}")
        for path in r.unsalvageable:
            say(f"   no complete audio page in {path} (kept as-is)")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    from historia.transcription.export import ExportError, export_transcript

    try:
        chronicle = Chronicle.open(Path(args.chronicle))
        out = export_transcript(
            chronicle.open_session_vault(args.session),
            SystemClock(),
            run_id=args.run,
            chronicle_name=chronicle.name,
        )
    except (ChronicleError, ExportError, FileNotFoundError) as e:
        raise SystemExit(str(e)) from e
    say(f"Wrote {out / 'segments.jsonl'}")
    say(f"Wrote {out / 'transcript.md'}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    from historia.verify import render, verify_session

    try:
        chronicle = Chronicle.open(Path(args.chronicle))
    except ChronicleError as e:
        raise SystemExit(str(e)) from e
    sessions = chronicle.list_sessions()
    if not sessions:
        raise SystemExit("This Chronicle has no sessions.")
    session_id = args.session or sessions[-1].id
    report = verify_session(chronicle.open_session_vault(session_id))
    say(render(report))
    if args.json:
        Path(args.json).write_text(report.to_json(), encoding="utf-8")
        say(f"\nWrote {args.json}")
    return 0 if report.ok else 1


TRANSCRIBE_PENDING = {"captured", "interrupted", "transcription_failed", "transcribing"}


def _hms(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


class ProgressPrinter:
    """Prints ``stage:`` lines on change and throttled ``progress:`` lines.

    The window parses these exact prefixes (``gui/sessions_page.py``).
    """

    def __init__(self, stt: object, interval_s: float = 2.0):
        self.stt = stt
        self.interval = interval_s
        self.last_stage = ""
        self.last_print = 0.0

    def __call__(self, p: object) -> None:
        import time as _time

        stage = p.stage  # type: ignore[attr-defined]
        if stage != self.last_stage:
            self.last_stage = stage
            say(f"stage: {self._stage_text(stage)}")
        now = _time.monotonic()
        if stage != "transcribing" or now - self.last_print < self.interval:
            return
        self.last_print = now
        parts = [
            f"progress: {p.fraction * 100:.1f}%",  # type: ignore[attr-defined]
            f"track {p.track_index}/{p.track_count}",  # type: ignore[attr-defined]
            f"{_hms(p.elapsed_s)} elapsed",
        ]  # type: ignore[attr-defined]
        if p.eta_s is not None:  # type: ignore[attr-defined]
            parts.append(f"~{_hms(p.eta_s)} left")  # type: ignore[attr-defined]
        if p.speed_x is not None:  # type: ignore[attr-defined]
            parts.append(f"{p.speed_x:.1f}x real time")  # type: ignore[attr-defined]
        say(" | ".join(parts))

    def _stage_text(self, stage: str) -> str:
        if stage == "loading model":
            name = getattr(self.stt, "model_name", "model")
            cached = getattr(self.stt, "model_cached", lambda: True)()
            return (
                f"loading {name}"
                if cached
                else f"downloading {name} (first use only; large-v3 is about 3 GB)"
            )
        return stage


def hotword_list(text: str) -> list[str]:
    """ "Skorn, Vugim , Aube d'Or" -> ["Skorn", "Vugim", "Aube d'Or"] (order kept, no repeats)."""
    return list(dict.fromkeys(t.strip() for t in text.split(",") if t.strip()))


def cmd_transcribe(args: argparse.Namespace) -> int:
    from historia.transcription.run import TranscriptionError, transcribe_session
    from historia.transcription.whisper import FasterWhisperStt, SttDeviceError

    try:
        chronicle = Chronicle.open(Path(args.chronicle))
    except ChronicleError as e:
        raise SystemExit(str(e)) from e
    hotwords = source = None
    purpose = "transcript"
    if args.hotwords and args.glossary_hotwords:
        raise SystemExit("Use either --hotwords or --glossary-hotwords, not both.")
    if args.hotwords:
        # Opt-in comparison run with an explicit list (evaluation, ADR 0010): the
        # glossary is not read or changed, and the list is recorded with the run.
        terms = hotword_list(args.hotwords)
        if not terms:
            raise SystemExit("--hotwords is empty.")
        hotwords = " ".join(terms)
        source = {"explicit_list": terms}
        purpose = "comparison"
    elif args.glossary_hotwords:
        # Opt-in comparison run (ADR 0010): a separate run with the glossary as
        # hotwords; it never replaces the transcript run and is shown in review as
        # alternative readings.
        from historia.review.glossary import Glossary

        glossary = Glossary(chronicle, SystemClock())
        terms = glossary.hotword_terms()
        if not terms:
            say("The glossary is empty: there is nothing to compare.")
            return 1
        hotwords = " ".join(terms)
        source = {"glossary_revision": glossary.revision, "chronicle_id": chronicle.id}
        purpose = "comparison"
    if args.session:
        targets = list(dict.fromkeys(args.session))
    else:
        pending = {"transcribed"} if purpose == "comparison" else TRANSCRIBE_PENDING
        targets = [s.id for s in chronicle.list_sessions() if s.state in pending]
        if not targets:
            say("No sessions waiting for transcription.")
            return 0
    try:
        stt = FasterWhisperStt(
            model=args.model,
            device=args.device,
            language=args.language,
            hotwords=hotwords,
            prompt_source=source,
        )
    except SttDeviceError as e:
        say(f"ERROR: {e}")
        return 3
    if purpose == "comparison":
        what = (
            f"{len(hotword_list(args.hotwords))} listed name(s)"
            if args.hotwords
            else f"{len(hotwords.split())} glossary word(s)"
        )
        say(
            f"Comparison run with {what} as hotwords "
            "(experimental; the transcript run is not replaced)."
        )
    device = getattr(stt, "device", "")
    where = {"cuda": "the NVIDIA GPU", "cpu": "the CPU"}.get(device, device or "?")
    say(f"Speech-to-text: {getattr(stt, 'model_name', 'model')} on {where} (local; no upload).")
    warning = getattr(stt, "warning", None)
    if warning:
        say("!" * 72)
        say(f"WARNING: {warning}")
        say("!" * 72)
    import time as _time

    from historia.transcription.run import format_duration

    ok = True
    titles = {s.id: s.title for s in chronicle.list_sessions()}
    batch_started = _time.monotonic()
    for n, sid in enumerate(targets, 1):
        say(f"session: {n}/{len(targets)} {titles.get(sid) or sid}")
        started = _time.monotonic()
        try:
            report = transcribe_session(
                chronicle, sid, stt, SystemClock(), progress=ProgressPrinter(stt), purpose=purpose
            )
        except TranscriptionError as e:
            say(f"   skipped: {e}")
            ok = False
            continue
        except SttDeviceError as e:
            say(f"ERROR: {e}")
            return 3
        took = format_duration(_time.monotonic() - started)  # export included
        speed = f", {report.speed_x:.1f}x real time" if report.speed_x else ""
        if report.status == "completed":
            say(f"   done: {report.segments} segment(s) in {took}{speed}, run {report.run_id}")
            guidance = (stt.describe().get("guidance") or {}).get("hotwords")
            if guidance:
                cut = " (TRUNCATED by faster-whisper)" if guidance.get("truncated") else ""
                say(
                    f"   hotwords: {guidance.get('tokens')} of {guidance.get('token_limit')} "
                    f"tokens used{cut}"
                )
            if report.transcript_dir:
                say(f"   transcript: {Path(report.transcript_dir) / 'transcript.md'}")
            if report.export_error:
                say(f"   export failed ({report.export_error}); run: historia export")
        else:
            say(f"   FAILED after {took} ({report.error}); audio is untouched, run again to retry")
            ok = False
            if report.error and report.error.startswith("SttDeviceError"):
                return 3  # the next session would fail the same way
    batch_took = format_duration(_time.monotonic() - batch_started)
    say(f"finished: {len(targets)} session(s) in {batch_took}")
    return 0 if ok else 1


def cmd_record(args: argparse.Namespace) -> int:
    try:
        chronicle = Chronicle.open(Path(args.chronicle))
    except ChronicleError as e:
        raise SystemExit(str(e)) from e
    pending = sessions_needing_recovery(chronicle)
    if pending:
        say(
            f"Note: {len(pending)} earlier session(s) were left unfinished by a crash. "
            f'Run:  historia recover --chronicle "{chronicle.root}"'
        )
    svc = _connect()
    try:
        guilds = svc.list_guilds()
        guild_id = choose("server", [(g.id, g.name) for g in guilds], args.guild)
        channels = [c for c in svc.list_voice_channels(guild_id) if c.can_connect]
        channel_id = choose("voice channel", [(c.id, c.name) for c in channels], args.channel)
        title = args.title or ask("Session name: ")
        session = RecordingSession(
            chronicle, title, svc, SystemClock(), capture_info=svc.capture_info()
        )
        return _run_session(svc, session, guild_id, channel_id)
    finally:
        svc.close()


def _run_session(
    svc: DiscordService, session: RecordingSession, guild_id: str, channel_id: str
) -> int:
    runner = SessionRunner(session)
    svc.bind_session(runner.post, session.origin_mono_ns)
    runner.start()
    seen: set[str] = set()
    last_state: list[SessionState] = [session.state]

    def watch(status: SessionStatus) -> None:
        for p in status.participants:
            if p.discord_user_id not in seen:
                seen.add(p.discord_user_id)
                if status.state is SessionState.RECORDING and p.consent is ConsentState.PENDING:
                    say(
                        f"\n!! {p.display_name} joined and is NOT recorded. "
                        f"Type 'c <n>' after asking for consent ('l' lists numbers)."
                    )
        if status.state is not last_state[0]:
            last_state[0] = status.state
            say(f"\n== Session state: {status.state.value.upper()}")
            for f in status.faults:
                say(f"   fault: {f}")

    runner.listeners.append(watch)
    try:
        joined = svc.join(guild_id, channel_id)
        runner.call(
            session.connected,
            list(joined.members),
            guild_id=joined.guild_id,
            guild_name=joined.guild_name,
            channel_id=joined.channel_id,
            channel_name=joined.channel_name,
        )
        say(f"Joined '{joined.channel_name}' on '{joined.guild_name}'. Nothing is recorded yet.")
        _collect_consent(runner, session)
        if ask("Press Enter to START recording, or type q to cancel: ").lower() == "q":
            runner.call(session.stop)
            say("Cancelled; nothing was recorded.")
            return 0
        runner.call(session.start)
        say("== RECORDING. Commands: l (list), c <n> (consent), x <n> (exclude/withdraw), stop")
        _recording_loop(runner, session)
    except KeyboardInterrupt:
        say("\nStopping...")
    except (SidecarError, SessionError) as e:
        say(f"Error: {e}")
    finally:
        final = runner.call(session.stop)
        runner.stop()
        svc.unbind_session()
    say(f"Final state: {final.value.upper()}")
    say(f"Session folder: {session.vault.root}")
    return 0 if final is SessionState.CAPTURED else 1


def _collect_consent(runner: SessionRunner, session: RecordingSession) -> None:
    while True:
        status = runner.status()
        pending = [p for p in status.participants if p.present and not p.consent.resolved]
        if not pending:
            if status.can_start:
                return
            say("Nobody to record in this channel yet; waiting (Ctrl+C to quit).")
            threading.Event().wait(2.0)
            continue
        for p in pending:
            while True:
                a = ask(f"Has {p.display_name} consented to being recorded? [y/n]: ").lower()
                if a in ("y", "n"):
                    state = ConsentState.CONSENTED if a == "y" else ConsentState.EXCLUDED
                    runner.call(session.set_consent, p.discord_user_id, state)
                    break


def _recording_loop(runner: SessionRunner, session: RecordingSession) -> None:
    while runner.call(lambda: session.state) is SessionState.RECORDING:
        try:
            line = ask("> ")
        except EOFError:
            return
        parts = line.split()
        if not parts:
            continue
        cmd = parts[0].lower()
        if cmd == "stop":
            return
        status = runner.status()
        if cmd == "l":
            say(f"state {status.state.value}, {status.offset_ns / 1e9:.0f} s since creation")
            for row in _roster_lines(status):
                say(row)
        elif cmd in ("c", "x") and len(parts) == 2 and parts[1].isdigit():
            idx = int(parts[1]) - 1
            if not 0 <= idx < len(status.participants):
                say("no such participant")
                continue
            p = status.participants[idx]
            state = ConsentState.CONSENTED if cmd == "c" else ConsentState.EXCLUDED
            try:
                runner.call(session.set_consent, p.discord_user_id, state)
                say(f"{p.display_name}: {runner.status().participants[idx].consent.value}")
            except SessionError as e:
                say(f"refused: {e}")
        else:
            say("commands: l, c <n>, x <n>, stop")


# -- entry point ------------------------------------------------------------------------


def cmd_review(args: argparse.Namespace) -> int:
    """Corrected-transcript status, export, and per-line history (Phase 2, ADR 0009)."""
    from historia.review.base import BaseError
    from historia.review.effective import export_effective
    from historia.review.session import ReviewError, ReviewSession, describe_event

    try:
        chronicle = Chronicle.open(Path(args.chronicle))
        vault = chronicle.open_session_vault(args.session)
        review = ReviewSession(vault, SystemClock(), write=False)
    except (ChronicleError, FileNotFoundError, BaseError, ReviewError) as e:
        raise SystemExit(str(e)) from e
    try:
        lines = review.lines()
        if args.action == "status":
            say(f"Review base: {review.base.id if review.base else 'not started'}")
            say(f"STT run: {review.stt_run_id}")
            say(f"Revision: {review.revision}")
            say(
                f"Lines: {len(lines)} ({sum(x.corrected for x in lines)} corrected, "
                f"{sum(x.reviewed for x in lines)} reviewed, "
                f"{sum(x.excluded is not None for x in lines)} excluded, "
                f"{sum(x.unclear is not None for x in lines)} unclear)"
            )
            report = review.journal_report
            if report.torn_tail or report.bad_lines:
                say(f"Journal: unreadable lines {report.bad_lines} torn tail {report.torn_tail}")
            for c in review.conflicts:
                say(f"CONFLICT (seq {c.seq}, event {c.event_id}): {c.reason}")
            return 1 if review.conflicts else 0
        if args.action == "export":
            out = export_effective(review, SystemClock(), chronicle.name)
            say(f"Wrote {out / 'effective.jsonl'} (revision {review.revision})")
            say(f"Wrote {out / 'effective.md'}")
            return 0
        if not args.line:
            raise SystemExit("history needs --line LINE_ID")
        names = [(p["id"], p.get("display_name", p["id"])) for p in review.participants()]
        for h in review.history(args.line):
            e = h.event
            undone = f"  (reverted by {h.reverted_by[:8]})" if h.reverted_by else ""
            why = f" — {e['reason']}" if e.get("reason") else ""
            what = describe_event(e, names)
            say(f"#{e['seq']} {e['utc'][:19]} {e['author']}: {what}{why}{undone}")
        return 0
    finally:
        review.close()


def cmd_eval(args: argparse.Namespace) -> int:
    """Measure STT quality against reviewed text (design study N5)."""
    from historia.evaluation.harness import baseline_report, record, run_experiment, summary_lines
    from historia.review.base import BaseError
    from historia.review.glossary import Glossary
    from historia.review.session import ReviewError, ReviewSession

    try:
        chronicle = Chronicle.open(Path(args.chronicle))
        review = ReviewSession(
            chronicle.open_session_vault(args.session), SystemClock(), write=False
        )
    except (ChronicleError, FileNotFoundError, BaseError, ReviewError) as e:
        raise SystemExit(str(e)) from e
    glossary = Glossary(chronicle, SystemClock())
    try:
        if args.action == "baseline":
            result = baseline_report(review, glossary)
            result["name"] = "baseline"
        else:
            from historia.transcription.whisper import FasterWhisperStt, SttDeviceError

            if args.hotwords and (args.glossary_hotwords or args.glossary_prompt):
                raise SystemExit("Use either --hotwords or the glossary options, not both.")
            hotwords = " ".join(glossary.hotword_terms()) if args.glossary_hotwords else None
            prompt = ", ".join(glossary.hotword_terms()) if args.glossary_prompt else None
            source = {"glossary_revision": glossary.revision} if hotwords or prompt else None
            if args.hotwords:
                terms = hotword_list(args.hotwords)
                hotwords = " ".join(terms) or None
                source = {"explicit_list": terms}
            try:
                stt = FasterWhisperStt(
                    model=args.model,
                    device=args.device,
                    language=args.language,
                    hotwords=hotwords,
                    initial_prompt=prompt,
                    prompt_source=source,
                )
            except SttDeviceError as e:
                say(f"ERROR: {e}")
                return 3
            result = run_experiment(
                review,
                glossary,
                stt,
                args.name,
                SystemClock(),
                context_s=args.context_s,
                limit=args.limit,
                progress=lambda i, n: say(f"progress: {100 * i / max(1, n):.1f}%"),
            )
        path = record(chronicle.root, result)
    finally:
        review.close()
    for line in summary_lines(result):
        say(line)
    say(f"Recorded in {path}")
    return 0 if result.get("status", "ok") != "failed" else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="historia", description="Consent-driven TTRPG recorder")
    p.add_argument("-v", "--verbose", action="store_true", help="log to stderr")
    sub = p.add_subparsers(dest="command")

    t = sub.add_parser("token", help="store or clear the Discord bot token")
    t.add_argument("action", choices=["set", "clear", "status"])
    t.set_defaults(func=cmd_token)

    c = sub.add_parser("chronicle", help="create a Chronicle (a campaign's library)")
    c.add_argument("path")
    c.add_argument("--name", required=True)
    c.set_defaults(func=cmd_chronicle)

    d = sub.add_parser("discord", help="log in and list servers and voice channels")
    d.set_defaults(func=cmd_discord)

    rc = sub.add_parser("recover", help="finalize sessions a crash left unfinished")
    rc.add_argument("--chronicle", required=True)
    rc.set_defaults(func=cmd_recover)

    tr = sub.add_parser("transcribe", help="transcribe captured sessions locally (Whisper)")
    tr.add_argument("--chronicle", required=True)
    tr.add_argument(
        "--session",
        action="append",
        help="session id; repeat for several (default: every session waiting)",
    )
    tr.add_argument(
        "--model", default="auto", help="auto, large-v3, large-v3-turbo, medium, small, base, tiny"
    )
    tr.add_argument(
        "--device",
        default="auto",
        choices=["auto", "cuda", "cpu"],
        help="auto/cuda require an NVIDIA GPU (error otherwise); cpu is very slow",
    )
    tr.add_argument("--language", help="e.g. en, fr (default: detect)")
    tr.add_argument(
        "--glossary-hotwords",
        action="store_true",
        help="experimental: an extra comparison run with the glossary as hotwords "
        "(never replaces the transcript; shown as alternative readings in review)",
    )
    tr.add_argument(
        "--hotwords",
        metavar="NAMES",
        help="experimental: like --glossary-hotwords, with an explicit comma-separated list "
        '("Skorn, Vugim, Aube d\'Or"); the glossary is not read',
    )
    tr.set_defaults(func=cmd_transcribe)

    ex = sub.add_parser("export", help="rebuild a session's transcript.md and segments.jsonl")
    ex.add_argument("--chronicle", required=True)
    ex.add_argument("--session", required=True)
    ex.add_argument("--run", help="STT run id (default: the session's current run)")
    ex.set_defaults(func=cmd_export)

    rv = sub.add_parser("review", help="corrected transcript: status, export, line history")
    rv.add_argument("action", choices=["status", "export", "history"])
    rv.add_argument("--chronicle", required=True)
    rv.add_argument("--session", required=True)
    rv.add_argument("--line", help="line id (history)")
    rv.set_defaults(func=cmd_review)

    ev = sub.add_parser("eval", help="measure transcription quality against reviewed text")
    ev.add_argument("action", choices=["baseline", "stt"])
    ev.add_argument("--chronicle", required=True)
    ev.add_argument("--session", required=True)
    ev.add_argument("--name", default="experiment", help="label for this experiment (stt)")
    ev.add_argument("--model", default="auto")
    ev.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    ev.add_argument("--language", help="e.g. fr (default: detect)")
    ev.add_argument(
        "--glossary-hotwords", action="store_true", help="pass glossary names as hotwords"
    )
    ev.add_argument(
        "--glossary-prompt", action="store_true", help="pass glossary names as initial_prompt"
    )
    ev.add_argument("--hotwords", metavar="NAMES", help="explicit comma-separated hotword list")
    ev.add_argument("--context-s", type=float, default=20.0, help="audio around each line (max 30)")
    ev.add_argument("--limit", type=int, help="score only the first N reference lines")
    ev.set_defaults(func=cmd_eval)

    v = sub.add_parser("verify", help="evidence report for a session (gate test)")
    v.add_argument("--chronicle", required=True)
    v.add_argument("--session", help="session id (default: the most recent)")
    v.add_argument("--json", help="also write the report as JSON to this file")
    v.set_defaults(func=cmd_verify)

    r = sub.add_parser("record", help="record a session from the command line")
    r.add_argument("--chronicle", required=True)
    r.add_argument("--title")
    r.add_argument("--guild")
    r.add_argument("--channel")
    r.set_defaults(func=cmd_record)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(verbose=args.verbose)
    if not getattr(args, "func", None):
        build_parser().print_help()
        return 0
    try:
        return int(args.func(args))
    except SidecarError as e:
        say(f"Discord error: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
