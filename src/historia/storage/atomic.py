"""Atomic, durable file primitives.

- ``write_new_file``: evidence that must never be overwritten (temp, fsync, exclusive
  rename; fails if the target exists).
- ``replace_file``: metadata snapshots such as manifest.json (temp, fsync, replace).
- ``PartialChunk``: a streaming audio chunk written to ``<name>.partial`` and renamed
  exclusively to its final name on commit. A crash leaves the partial for recovery.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import uuid
from pathlib import Path


def fsync_dir(path: Path) -> None:
    """Persist a directory entry after rename. Windows has no directory fsync."""
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exclusive_rename(src: Path, dst: Path) -> None:
    """Rename ``src`` to ``dst``, raising FileExistsError instead of overwriting."""
    if os.name == "nt":
        os.rename(src, dst)  # Windows rename refuses an existing target
    else:
        os.link(src, dst)  # fails with EEXIST; rename() would silently overwrite
        os.unlink(src)
    fsync_dir(dst.parent)


def _tmp_sibling(path: Path) -> Path:
    return path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")


def _write_synced(path: Path, data: bytes) -> None:
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def write_new_file(path: Path, data: bytes) -> None:
    if path.exists():
        raise FileExistsError(path)
    tmp = _tmp_sibling(path)
    try:
        _write_synced(tmp, data)
        exclusive_rename(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def replace_file(path: Path, data: bytes) -> None:
    tmp = _tmp_sibling(path)
    try:
        _write_synced(tmp, data)
        os.replace(tmp, path)
        fsync_dir(path.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def partial_path(final: Path) -> Path:
    return final.with_name(final.name + ".partial")


class PartialChunk:
    """Streams bytes to ``<final>.partial``; ``commit`` renames it to ``final``.

    On any failure the partial file is deliberately left on disk: it is evidence and
    recovery can salvage its complete pages.
    """

    def __init__(self, final: Path):
        if final.exists():
            raise FileExistsError(final)
        self.final = final
        self.partial = partial_path(final)
        self._f = self.partial.open("xb")
        self._sha = hashlib.sha256()
        self.byte_length = 0
        self.closed = False

    def write(self, data: bytes) -> None:
        self._f.write(data)
        self._sha.update(data)
        self.byte_length += len(data)

    def sync(self) -> None:
        self._f.flush()
        os.fsync(self._f.fileno())

    def commit(self) -> str:
        """Make the chunk durable under its final name and return its sha256."""
        self.sync()
        self._f.close()
        self.closed = True
        exclusive_rename(self.partial, self.final)
        return self._sha.hexdigest()

    def abandon(self) -> None:
        """Close the handle after a failure, keeping the partial file."""
        if not self.closed:
            with contextlib.suppress(OSError):
                self._f.close()
            self.closed = True


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()
