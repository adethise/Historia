"""Start llama.cpp's ``llama-server`` for one classification, and stop it after (ADR 0016).

The server is a child of the classification worker and lives only as long as it:

- it listens on 127.0.0.1 only, on a free port;
- on Windows it is put in a job object that kills it when the worker exits, even if the
  worker is killed (the window's Stop button), so the model never stays in video memory;
- its output goes to ``llama-server.log`` next to Historia's own logs. llama.cpp logs
  timings and settings at its default verbosity, not the text of requests.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from historia.skills.provider import ProviderError

DEFAULT_CONTEXT = 32_768
START_TIMEOUT_S = 300.0  # loading a 20 GB model from a slow disk takes a while


@dataclass(frozen=True)
class ServerConfig:
    exe: Path
    model: Path
    context: int = DEFAULT_CONTEXT
    gpu_layers: int = 999  # everything on the GPU; fewer for small cards
    extra_args: tuple[str, ...] = ()
    log_file: Path | None = None
    #: Program that runs ``exe`` (tests: the Python interpreter for a stand-in script).
    launcher: tuple[str, ...] = ()

    @property
    def alias(self) -> str:
        """The model name the server answers with: the file name without ``.gguf``."""
        return self.model.stem

    def describe(self) -> dict[str, Any]:
        stat = self.model.stat()
        return {
            "runtime": "llama.cpp llama-server",
            "exe": self.exe.name,
            "model_file": self.model.name,
            "model_bytes": stat.st_size,
            "context": self.context,
            "gpu_layers": self.gpu_layers,
            "extra_args": list(self.extra_args),
        }


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _Job:
    """A Windows job object that kills its processes when its last handle closes."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32.CreateJobObjectW.restype = wintypes.HANDLE
        self._k32.OpenProcess.restype = wintypes.HANDLE
        self.handle = self._k32.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObject failed")

        class Basic(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class Io(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class Extended(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", Basic),
                ("IoInfo", Io),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = self._k32.SetInformationJobObject(
            self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)
        )  # 9: JobObjectExtendedLimitInformation
        if not ok:
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")

    def add(self, pid: int) -> None:
        import ctypes

        process = self._k32.OpenProcess(0x0101, False, pid)  # SET_QUOTA | TERMINATE
        if not process:
            raise OSError(ctypes.get_last_error(), "OpenProcess failed")
        try:
            if not self._k32.AssignProcessToJobObject(self.handle, process):
                raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
        finally:
            self._k32.CloseHandle(process)

    def close(self) -> None:
        if self.handle:
            self._k32.CloseHandle(self.handle)
            self.handle = None


@dataclass
class LlamaServer:
    config: ServerConfig
    port: int = 0
    process: subprocess.Popen[bytes] | None = field(default=None, repr=False)
    _job: _Job | None = field(default=None, repr=False)
    _log: IO[bytes] | None = field(default=None, repr=False)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def command(self) -> list[str]:
        c = self.config
        return [
            *c.launcher,
            str(c.exe),
            "--model",
            str(c.model),
            "--alias",
            c.alias,
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "--ctx-size",
            str(c.context),
            "--n-gpu-layers",
            str(c.gpu_layers),
            "--parallel",
            "1",
            "--jinja",
            "--reasoning",
            "off",  # labels come from the answer alone; thinking only costs time here
            "--no-webui",  # no chat page on this computer's port
            "--no-slots",  # /slots can show the prompt, i.e. transcript text
            *c.extra_args,
        ]

    def start(self) -> str:
        """Start and wait until the model is loaded. Returns the server's URL."""
        c = self.config
        for path, what in ((c.exe, "llama-server"), (c.model, "model file")):
            if not path.is_file():
                raise ProviderError("setup", f"the {what} was not found: {path}")
        self.port = self.port or free_port()
        if c.log_file is not None:
            c.log_file.parent.mkdir(parents=True, exist_ok=True)
            self._log = c.log_file.open("ab")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            self.process = subprocess.Popen(  # noqa: S603 - a configured local program
                self.command(),
                stdin=subprocess.DEVNULL,
                stdout=self._log or subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
        except OSError as e:
            self.stop()
            raise ProviderError("setup", f"llama-server could not be started: {e}") from e
        if os.name == "nt":
            try:
                self._job = _Job()
                self._job.add(self.process.pid)
            except OSError:
                self._job = None  # still stopped by stop(); only a killed worker leaks it
        self._wait_ready()
        return self.url

    def _wait_ready(self, timeout_s: float = START_TIMEOUT_S) -> None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                code = self.process.returncode
                self.stop()
                raise ProviderError(
                    "setup",
                    f"llama-server stopped while loading the model (exit code {code}); "
                    "see llama-server.log. The model may not fit in video memory.",
                )
            try:
                with opener.open(self.url + "/health", timeout=2) as r:
                    if json.loads(r.read() or b"{}").get("status", "ok") == "ok":
                        return
            except (urllib.error.URLError, ConnectionError, TimeoutError, ValueError):
                pass
            time.sleep(0.5)
        self.stop()
        raise ProviderError("setup", "llama-server did not finish loading the model in time")

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=15)
        self.process = None
        if self._job is not None:
            self._job.close()
            self._job = None
        if self._log is not None:
            with contextlib.suppress(OSError):
                self._log.close()
            self._log = None

    def __enter__(self) -> LlamaServer:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()
