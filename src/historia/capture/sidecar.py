"""Supervises the capture sidecar process and speaks its JSON-lines protocol.

The token is sent once on stdin inside the ``hello`` command and never logged.
Sidecar stderr is logged through ``redact``. If the process exits without being
asked to, ``on_event`` receives ``{"type": "process_exit", "expected": False}`` so
the session can finalize as interrupted.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any

from historia.redaction import redact

log = logging.getLogger(__name__)

EventHandler = Callable[[dict[str, Any]], None]


class SidecarError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ClockSync:
    """``python_perf_ns = sidecar_ns - offset_ns`` (both QPC on Windows, ADR 0004)."""

    offset_ns: int
    rtt_ns: int
    samples: int

    def to_local(self, sidecar_ns: int) -> int:
        return sidecar_ns - self.offset_ns


class SidecarProcess:
    def __init__(self, command: list[str], on_event: EventHandler, cwd: str | None = None):
        self._command = command
        self._cwd = cwd
        self._on_event = on_event
        self._proc: subprocess.Popen[bytes] | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, Future[dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._closing = False
        self.exited = threading.Event()
        self.returncode: int | None = None

    def start(self) -> None:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self._proc = subprocess.Popen(  # noqa: S603 - fixed command from configuration
            self._command,
            cwd=self._cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=flags,
        )
        threading.Thread(target=self._read_stdout, name="sidecar-stdout", daemon=True).start()
        threading.Thread(target=self._read_stderr, name="sidecar-stderr", daemon=True).start()

    @property
    def running(self) -> bool:
        return self._proc is not None and not self.exited.is_set()

    def _write(self, obj: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None or self.exited.is_set():
            raise SidecarError("not_running", "capture sidecar is not running")
        line = (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8")
        with self._write_lock:
            try:
                self._proc.stdin.write(line)
                self._proc.stdin.flush()
            except OSError as e:
                raise SidecarError("not_running", "capture sidecar pipe closed") from e

    def send(self, cmd: str, **fields: Any) -> None:
        self._write({"cmd": cmd, **fields})

    def request(self, cmd: str, timeout: float = 30.0, **fields: Any) -> dict[str, Any]:
        request_id = next(self._ids)
        future: Future[dict[str, Any]] = Future()
        with self._lock:
            self._pending[request_id] = future
        try:
            self._write({"cmd": cmd, "id": request_id, **fields})
            reply = future.result(timeout=timeout)
        except FutureTimeout:
            raise SidecarError("timeout", f"no reply to {cmd} within {timeout:.0f} s") from None
        finally:
            with self._lock:
                self._pending.pop(request_id, None)
        if reply.get("type") == "error":
            raise SidecarError(str(reply.get("code", "error")), str(reply.get("message", "")))
        return reply

    def measure_clock(self, samples: int = 8) -> ClockSync:
        best: tuple[int, int] | None = None
        for _ in range(samples):
            t0 = time.perf_counter_ns()
            reply = self.request("ping", timeout=5.0)
            t1 = time.perf_counter_ns()
            rtt = t1 - t0
            offset = int(reply["t_ns"]) - (t0 + t1) // 2
            if best is None or rtt < best[1]:
                best = (offset, rtt)
        assert best is not None
        return ClockSync(offset_ns=best[0], rtt_ns=best[1], samples=samples)

    def close(self, timeout: float = 5.0) -> None:
        self._closing = True
        if self._proc is None:
            return
        if not self.exited.is_set():
            with contextlib.suppress(SidecarError):
                self.request("shutdown", timeout=timeout)
        try:
            self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=timeout)
        self.exited.wait(timeout=timeout)

    def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        for raw in self._proc.stdout:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                log.warning("sidecar wrote a malformed line")
                continue
            request_id = msg.get("id")
            if request_id is not None:
                with self._lock:
                    future = self._pending.get(request_id)
                if future is not None and not future.done():
                    future.set_result(msg)
                    continue
            try:
                self._on_event(msg)
            except Exception:  # noqa: BLE001 - one bad handler must not kill the reader
                log.exception("sidecar event handler failed")
        self.returncode = self._proc.wait()
        self.exited.set()
        with self._lock:
            for future in self._pending.values():
                if not future.done():
                    future.set_result(
                        {"type": "error", "code": "not_running", "message": "sidecar exited"}
                    )
        expected = self._closing
        if not expected:
            log.error("capture sidecar exited unexpectedly (code %s)", self.returncode)
        try:
            self._on_event(
                {"type": "process_exit", "returncode": self.returncode, "expected": expected}
            )
        except Exception:  # noqa: BLE001
            log.exception("sidecar exit handler failed")

    def _read_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        for raw in self._proc.stderr:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                log.info("sidecar: %s", redact(line))
