"""Guards: a torn write, or an existing evidence file being overwritten."""

import errno
import os
from pathlib import Path

import pytest

from historia.storage import atomic
from historia.storage.atomic import (
    PartialChunk,
    exclusive_rename,
    replace_file,
    sha256_file,
    write_new_file,
)
from historia.storage.journal import append_jsonl, read_jsonl


def test_write_new_file_refuses_to_overwrite(tmp_path: Path) -> None:
    target = tmp_path / "a.bin"
    write_new_file(target, b"first")
    with pytest.raises(FileExistsError):
        write_new_file(target, b"second")
    assert target.read_bytes() == b"first"


def test_exclusive_rename_refuses_existing_target(tmp_path: Path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.write_bytes(b"new")
    dst.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        exclusive_rename(src, dst)
    assert dst.read_bytes() == b"old"
    assert src.read_bytes() == b"new"


def test_disk_full_during_write_leaves_no_target_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(fd: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(atomic.os, "fsync", fail)
    with pytest.raises(OSError):
        write_new_file(tmp_path / "x.json", b"{}")
    assert list(tmp_path.iterdir()) == []


def test_replace_failure_keeps_previous_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "manifest.json"
    replace_file(target, b"v1")

    def fail(src: object, dst: object) -> None:
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(atomic.os, "replace", fail)
    with pytest.raises(OSError):
        replace_file(target, b"v2")
    assert target.read_bytes() == b"v1"
    assert [p.name for p in tmp_path.iterdir()] == ["manifest.json"]


def test_partial_chunk_commit_and_checksum(tmp_path: Path) -> None:
    final = tmp_path / "000001.ogg"
    chunk = PartialChunk(final)
    chunk.write(b"abc")
    chunk.write(b"def")
    digest = chunk.commit()
    assert final.read_bytes() == b"abcdef"
    assert not chunk.partial.exists()
    assert digest == sha256_file(final)
    assert chunk.byte_length == 6


def test_partial_chunk_refuses_existing_final(tmp_path: Path) -> None:
    final = tmp_path / "000001.ogg"
    final.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        PartialChunk(final)
    assert final.read_bytes() == b"keep"


def test_partial_chunk_failure_keeps_partial_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunk = PartialChunk(tmp_path / "000001.ogg")
    chunk.write(b"page1")
    chunk.sync()
    real_fsync = os.fsync

    def fail(fd: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(atomic.os, "fsync", fail)
    chunk.write(b"page2")
    with pytest.raises(OSError):
        chunk.commit()
    monkeypatch.setattr(atomic.os, "fsync", real_fsync)
    chunk.abandon()
    assert chunk.partial.read_bytes().startswith(b"page1")
    assert not chunk.final.exists()


def test_journal_skips_torn_tail(tmp_path: Path) -> None:
    j = tmp_path / "audit.jsonl"
    append_jsonl(j, {"event": "a"})
    append_jsonl(j, {"event": "b"})
    with j.open("ab") as f:
        f.write(b'{"event": "c", "trunc')
    read = read_jsonl(j)
    assert [r["event"] for r in read.records] == ["a", "b"]
    assert read.torn_tail
    assert read.bad_lines == []


def test_append_after_torn_tail_keeps_the_new_record(tmp_path: Path) -> None:
    """A record appended after a crash (e.g. by recovery) must not merge into the
    torn line and be lost with it. The torn bytes stay, reported as a bad line."""
    j = tmp_path / "chunks.jsonl"
    append_jsonl(j, {"event": "a"})
    with j.open("ab") as f:
        f.write(b'{"event": "b", "trunc')
    append_jsonl(j, {"event": "c"})
    read = read_jsonl(j)
    assert [r["event"] for r in read.records] == ["a", "c"]
    assert read.bad_lines == [2] and not read.torn_tail
    assert b'"trunc' in j.read_bytes()
