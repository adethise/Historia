"""Cross-process lock marking a session as owned by a live recorder.

Held for the whole life of a RecordingSession. The operating system releases it when
the process dies, so a lock that can be acquired means nobody is recording that
session and recovery may touch it.
"""

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path
from typing import IO

LOCK_NAME = ".lock"

if os.name == "nt":
    import msvcrt

    def _lock(f: IO[bytes]) -> None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(f: IO[bytes]) -> None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock(f: IO[bytes]) -> None:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(f: IO[bytes]) -> None:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


class SessionLocked(Exception):
    pass


class SessionLock:
    def __init__(self, session_dir: Path):
        self.path = session_dir / LOCK_NAME
        self._f: IO[bytes] | None = None

    def acquire(self) -> None:
        f = self.path.open("a+b")
        try:
            _lock(f)
        except OSError as e:
            f.close()
            raise SessionLocked(f"session {self.path.parent.name} is in use") from e
        self._f = f

    def try_acquire(self, timeout: float = 0.0) -> bool:
        """Acquire, retrying for up to ``timeout`` seconds.

        Windows releases a killed process's locks asynchronously ("depends upon
        available system resources", LockFileEx docs), so callers checking for a
        dead recorder should allow a few seconds.
        """
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.acquire()
            except SessionLocked:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.05)
                continue
            return True

    @property
    def held(self) -> bool:
        return self._f is not None

    def release(self) -> None:
        f, self._f = self._f, None
        if f is not None:
            with contextlib.suppress(OSError):
                _unlock(f)
            f.close()

    def __enter__(self) -> SessionLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()
