"""Download the catalog's files (ADR 0016, amendment of 2026-11-30).

- Only HTTPS, and only to Hugging Face and GitHub (redirects included).
- Nothing about the user or their sessions is sent: a plain GET of a public file.
- A download is written to ``<file>.part`` and resumes after a cancel, a crash or a
  lost connection. The finished file must have the catalog's exact size and SHA-256,
  or it is deleted and refused; only then is it renamed into place, with a
  ``.sha256`` file beside it so later checks are instant.
- Never during a recording: the dialog that starts it refuses while one runs.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import ssl
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from historia.skills.model_catalog import (
    DOWNLOADS_DIR,
    SERVER_EXE,
    Download,
    Runtime,
    runtime_dir,
)
from historia.storage.atomic import replace_file

ALLOWED_HOSTS = ("huggingface.co", "hf.co", "github.com", "githubusercontent.com")
CHUNK = 1 << 20
TIMEOUT_S = 60.0
SPACE_MARGIN = 1 << 30  # keep 1 GB free beyond the files

Progress = Callable[[int, int], None]  # bytes done, bytes in all
Cancelled = Callable[[], bool]


class DownloadError(Exception):
    pass


class DownloadCancelled(DownloadError):
    pass


class Response(Protocol):
    status: int

    def read(self, n: int) -> bytes: ...
    def close(self) -> None: ...


OpenUrl = Callable[[str, int], Response]  # url, byte offset -> response


def allowed(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(
        host == h or host.endswith("." + h) for h in ALLOWED_HOSTS
    )


class _KnownHostsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        if not allowed(newurl):
            raise DownloadError(f"refused a redirect to {urlsplit(newurl).hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _tls_context() -> ssl.SSLContext:
    """Certificates checked by Windows itself, like a browser (Python's own check can
    fail on a CDN that leaves out an intermediate certificate)."""
    import truststore

    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def open_url(url: str, offset: int) -> Response:
    """GET ``url`` from byte ``offset`` (a 206 answer resumes; a 200 starts over)."""
    if not allowed(url):
        raise DownloadError(f"refused to download from {urlsplit(url).hostname}")
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=_tls_context()), _KnownHostsOnly()
    )
    headers = {"User-Agent": "Historia"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 - https only
    try:
        return opener.open(request, timeout=TIMEOUT_S)  # noqa: S310
    except DownloadError:
        raise
    except OSError as e:  # URLError, HTTPError, timeouts
        raise DownloadError(f"the download failed: {e}") from e


def free_space(folder: Path) -> int:
    probe = folder
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def check_space(folder: Path, needed: int) -> None:
    free = free_space(folder)
    if needed + SPACE_MARGIN > free:
        raise DownloadError(
            f"not enough free space in {folder}: {needed / 1e9:.1f} GB needed, "
            f"{free / 1e9:.1f} GB free"
        )


def sidecar(path: Path) -> Path:
    return path.with_name(path.name + ".sha256")


def _legacy_sidecar(path: Path) -> Path:
    return path.with_suffix(".sha256")  # "model.sha256", written before this module


def is_verified(path: Path, d: Download) -> bool:
    """``path`` is this exact file, as recorded when it was checked."""
    if not path.is_file() or path.stat().st_size != d.size:
        return False
    for s in (sidecar(path), _legacy_sidecar(path)):
        try:
            if s.read_text(encoding="ascii").strip() == d.sha256:
                return True
        except OSError:
            continue
    return False


def _hash_file(path: Path, h: Any, cancelled: Cancelled, progress: Progress, total: int) -> int:
    done = 0
    with path.open("rb") as f:
        while block := f.read(CHUNK * 16):
            if cancelled():
                raise DownloadCancelled("cancelled")
            h.update(block)
            done += len(block)
            progress(done, total)
    return done


def fetch(
    d: Download,
    dest: Path,
    *,
    progress: Progress = lambda done, total: None,
    cancelled: Cancelled = lambda: False,
    open_url: OpenUrl = open_url,
) -> Path:
    """``dest``, downloaded and verified (or already there and verified)."""
    if is_verified(dest, d):
        progress(d.size, d.size)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        # Same name, no record of a check: hash it, never overwrite it blindly.
        h = hashlib.sha256()
        if dest.stat().st_size == d.size:
            _hash_file(dest, h, cancelled, progress, d.size)
        if h.hexdigest() != d.sha256:
            raise DownloadError(
                f"{dest} already exists and is not the expected file; move it away first"
            )
        replace_file(sidecar(dest), (d.sha256 + "\n").encode("ascii"))
        return dest
    part = dest.with_name(dest.name + ".part")
    offset = part.stat().st_size if part.exists() else 0
    if offset > d.size:
        part.unlink()
        offset = 0
    check_space(dest.parent, d.size - offset)
    h = hashlib.sha256()
    if offset:
        _hash_file(part, h, cancelled, progress, d.size)
    if offset < d.size:
        response = open_url(d.url, offset)
        try:
            if offset and response.status == 200:  # the server ignored the range
                offset, h = 0, hashlib.sha256()
            elif response.status not in (200, 206):
                raise DownloadError(f"the server answered {response.status}")
            done, too_long = offset, False
            with part.open("ab" if offset else "wb") as f:
                while block := response.read(CHUNK):
                    if cancelled():
                        raise DownloadCancelled("cancelled; it resumes where it stopped")
                    done += len(block)
                    if done > d.size:
                        too_long = True
                        break
                    f.write(block)
                    h.update(block)
                    progress(done, d.size)
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:
            raise DownloadError(f"the download stopped: {e}; try again to resume") from e
        finally:
            response.close()
        if too_long:
            part.unlink()
            raise DownloadError(f"{d.name} is larger than expected; it was not kept")
    size = part.stat().st_size
    if size != d.size or h.hexdigest() != d.sha256:
        if size >= d.size:  # complete but wrong: never keep it
            part.unlink()
            raise DownloadError(f"{d.name} is not the expected file (checksum differs)")
        raise DownloadError(f"{d.name} is incomplete; try again to resume")
    part.replace(dest)
    replace_file(sidecar(dest), (d.sha256 + "\n").encode("ascii"))
    return dest


def safe_extract(archive: Path, target: Path) -> None:
    """Unzip, refusing any entry that would land outside ``target``."""
    root = target.resolve()
    with zipfile.ZipFile(archive) as z:
        for member in z.infolist():
            out = (target / member.filename).resolve()
            if root != out and root not in out.parents:
                raise DownloadError(f"{archive.name} has an unsafe entry: {member.filename}")
        z.extractall(target)


def install_runtime(
    runtime: Runtime,
    root: Path,
    *,
    progress: Progress = lambda done, total: None,
    cancelled: Cancelled = lambda: False,
    open_url: OpenUrl = open_url,
) -> Path:
    """llama-server.exe of ``runtime`` under ``root``, downloaded and unzipped if needed."""
    target = runtime_dir(root, runtime)
    exe = target / SERVER_EXE
    if exe.is_file():
        progress(runtime.size, runtime.size)
        return exe
    if target.exists():
        raise DownloadError(f"{target} exists without {SERVER_EXE}; remove it and try again")
    check_space(root, runtime.size * 3)  # archives plus what they unzip to
    archives = []
    before = 0
    for a in runtime.archives:
        archives.append(
            fetch(
                a,
                root / DOWNLOADS_DIR / a.name,
                progress=lambda done, _t, b=before: progress(b + done, runtime.size),
                cancelled=cancelled,
                open_url=open_url,
            )
        )
        before += a.size
    staging = target.with_name(target.name + ".partial")
    if staging.exists():
        shutil.rmtree(staging)
    for a in archives:
        safe_extract(a, staging)
    if not (staging / SERVER_EXE).is_file():
        shutil.rmtree(staging)
        raise DownloadError(f"the llama.cpp archives hold no {SERVER_EXE}")
    staging.replace(target)
    return exe
