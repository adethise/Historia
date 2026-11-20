"""Runs a RecordingSession on its own thread.

All engine work happens on one thread: capture events (posted by the sidecar
reader), operator actions (submitted as calls), and the once-a-second tick. The GUI
and CLI only post work and read results, so a slow or frozen UI never blocks the
recorder, and the engine never touches UI objects.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any, TypeVar

from historia.capture.port import CaptureEvent
from historia.recording.session import RecordingSession, SessionStatus

log = logging.getLogger(__name__)

T = TypeVar("T")
_STOP = object()


class SessionRunner:
    def __init__(self, session: RecordingSession, tick_seconds: float = 1.0):
        self.session = session
        self._tick = tick_seconds
        self._queue: queue.Queue[Any] = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="recording-engine", daemon=True)
        self.listeners: list[Callable[[SessionStatus], None]] = []

    def start(self) -> None:
        self._thread.start()

    def post(self, event: CaptureEvent) -> None:
        """Thread-safe: queue a capture event (used as the capture adapter's sink)."""
        self._queue.put(event)

    def call(
        self, fn: Callable[..., T], *args: Any, timeout: float | None = 60.0, **kwargs: Any
    ) -> T:
        """Run ``fn`` on the engine thread and return its result (or raise its error)."""
        if threading.current_thread() is self._thread:
            return fn(*args, **kwargs)
        future: Future[T] = Future()
        self._queue.put((future, fn, args, kwargs))
        return future.result(timeout=timeout)

    def status(self) -> SessionStatus:
        return self.call(self.session.status)

    def stop(self, timeout: float = 30.0) -> None:
        if self._thread.is_alive():
            self._queue.put(_STOP)
            self._thread.join(timeout=timeout)

    def _loop(self) -> None:
        next_tick = time.monotonic() + self._tick
        while True:
            wait = max(0.0, next_tick - time.monotonic())
            try:
                item = self._queue.get(timeout=wait)
            except queue.Empty:
                item = None
            if item is _STOP:
                return
            if isinstance(item, tuple):
                future, fn, args, kwargs = item
                try:
                    future.set_result(fn(*args, **kwargs))
                except BaseException as e:  # noqa: BLE001 - delivered to the caller
                    future.set_exception(e)
                self._notify()
            elif item is not None:
                try:
                    self.session.handle(item)
                except Exception:  # noqa: BLE001 - keep recording other participants
                    log.exception("engine failed to handle a capture event")
            if time.monotonic() >= next_tick:
                try:
                    self.session.tick()
                except Exception:  # noqa: BLE001
                    log.exception("engine tick failed")
                next_tick = time.monotonic() + self._tick
                self._notify()

    def _notify(self) -> None:
        if not self.listeners:
            return
        status = self.session.status()
        for listener in list(self.listeners):
            try:
                listener(status)
            except Exception:  # noqa: BLE001
                log.exception("status listener failed")
