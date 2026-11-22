"""Make NVIDIA's pip-installed CUDA libraries visible to CTranslate2 on Windows.

faster-whisper's GPU path needs cuBLAS 12 and cuDNN 9, which the NVIDIA driver does
not provide. The optional ``cuda`` extra installs them as Python packages
(``nvidia-cublas-cu12``, ``nvidia-cudnn-cu12``) under ``site-packages/nvidia/*/bin``.
This module must run before ``ctranslate2`` is imported: it adds those folders to
the DLL search path and preloads the main DLLs by full path, so these exact copies
win over any other (CTranslate2 ships only cuDNN's small loader DLL).
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
from pathlib import Path

LIBRARY_FOLDERS = ("cublas", "cudnn", "cuda_nvrtc", "cuda_runtime")
PRELOAD = ("cublasLt64_12.dll", "cublas64_12.dll", "cudnn64_9.dll")

_enabled: list[str] | None = None


def nvidia_library_dirs() -> list[Path]:
    found: list[Path] = []
    for entry in sys.path:
        base = Path(entry or ".") / "nvidia"
        for name in LIBRARY_FOLDERS:
            folder = base / name / "bin"
            if folder.is_dir() and folder not in found:
                found.append(folder)
    return found


def enable_nvidia_libraries() -> list[str]:
    """Idempotent. Returns the folders made visible (empty off Windows or without the extra)."""
    global _enabled
    if _enabled is not None:
        return _enabled
    _enabled = []
    if os.name != "nt":
        return _enabled
    dirs = nvidia_library_dirs()
    for d in dirs:
        os.add_dll_directory(str(d))
    if dirs:
        os.environ["PATH"] = os.pathsep.join([*map(str, dirs), os.environ.get("PATH", "")])
    for d in dirs:
        for name in PRELOAD:
            dll = d / name
            if dll.is_file():
                # A failure here is reported later, with context, if CUDA is actually used.
                with contextlib.suppress(OSError):
                    ctypes.WinDLL(str(dll))
    _enabled = [str(d) for d in dirs]
    return _enabled
