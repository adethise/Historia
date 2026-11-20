"""Guards: lost or silently altered chunks; Chronicles mixing with unrelated folders."""

from pathlib import Path

import pytest

from historia.core.clock import FakeClock
from historia.core.models import ChunkRecord
from historia.storage.chronicle import Chronicle, ChronicleError
from historia.storage.vault import SessionVault


def _chronicle(tmp_path: Path) -> Chronicle:
    return Chronicle.create(
        tmp_path / "Strength of Thousands", "Strength of Thousands", FakeClock()
    )


def _commit(vault: SessionVault, pid: str, tid: str, seq: int, data: bytes) -> ChunkRecord:
    chunk = vault.open_chunk(pid, tid, seq)
    chunk.write(data)
    digest = chunk.commit()
    rec = ChunkRecord(
        id=f"c{seq}",
        track_id=tid,
        seq=seq,
        path=vault.relative(chunk.final),
        start_sample=0,
        sample_count=960,
        start_offset_ns=0,
        duration_ns=20_000_000,
        byte_length=chunk.byte_length,
        sha256=digest,
        packet_count=1,
        silence_frames=0,
    )
    vault.record_chunk(pid, tid, rec)
    return rec


def test_create_and_reopen_chronicle(tmp_path: Path) -> None:
    c = _chronicle(tmp_path)
    again = Chronicle.open(c.root)
    assert again.id == c.id
    assert again.name == "Strength of Thousands"


def test_chronicle_refuses_non_empty_folder(tmp_path: Path) -> None:
    folder = tmp_path / "busy"
    folder.mkdir()
    (folder / "something.txt").write_text("x")
    with pytest.raises(ChronicleError):
        Chronicle.create(folder, "X", FakeClock())


def test_chronicle_refuses_a_folder_inside_a_git_repository(tmp_path: Path) -> None:
    repo = tmp_path / "code"
    (repo / ".git").mkdir(parents=True)
    with pytest.raises(ChronicleError, match="git repository"):
        Chronicle.create(repo / "campaigns" / "Strength of Thousands", "X", FakeClock())
    assert not (repo / "campaigns").exists()


def test_chronicle_refuses_second_create(tmp_path: Path) -> None:
    c = _chronicle(tmp_path)
    with pytest.raises(ChronicleError):
        Chronicle.create(c.root, "Again", FakeClock())


def test_open_rejects_plain_folder(tmp_path: Path) -> None:
    with pytest.raises(ChronicleError):
        Chronicle.open(tmp_path)


def test_session_ids_cannot_collide(tmp_path: Path) -> None:
    c = _chronicle(tmp_path)
    c.create_session_vault("s1")
    with pytest.raises(FileExistsError):
        c.create_session_vault("s1")


def test_list_sessions_reads_manifests(tmp_path: Path) -> None:
    c = _chronicle(tmp_path)
    v = c.create_session_vault("s1")
    v.write_manifest({"id": "s1", "title": "Session 1", "state": "draft", "created_utc": "t"})
    (c.sessions_dir / "broken").mkdir()
    summaries = {s.id: s for s in c.list_sessions()}
    assert summaries["s1"].title == "Session 1"
    assert summaries["broken"].state == "unreadable"


def test_chunk_commit_verify_and_detect_tampering(tmp_path: Path) -> None:
    v = _chronicle(tmp_path).create_session_vault("s1")
    v.create_track("p1", "t1", {"id": "t1"})
    rec = _commit(v, "p1", "t1", 1, b"OggS-fake-audio")
    assert rec.path == "audio/p1/t1/000001.ogg"
    indexed = v.read_chunks("p1", "t1").records
    assert v.verify_chunk(indexed[0])
    (v.root / rec.path).write_bytes(b"OggS-fake-audiX")
    assert not v.verify_chunk(indexed[0])


def test_second_chunk_with_same_seq_is_refused(tmp_path: Path) -> None:
    v = _chronicle(tmp_path).create_session_vault("s1")
    v.create_track("p1", "t1", {"id": "t1"})
    _commit(v, "p1", "t1", 1, b"first")
    with pytest.raises(FileExistsError):
        v.open_chunk("p1", "t1", 1)
    assert (v.track_dir("p1", "t1") / "000001.ogg").read_bytes() == b"first"


def test_crash_between_rename_and_index_is_detectable(tmp_path: Path) -> None:
    v = _chronicle(tmp_path).create_session_vault("s1")
    v.create_track("p1", "t1", {"id": "t1"})
    _commit(v, "p1", "t1", 1, b"indexed")
    chunk = v.open_chunk("p1", "t1", 2)
    chunk.write(b"renamed but never indexed")
    chunk.commit()  # crash here: no record_chunk call
    orphans = v.unindexed_chunk_files()
    assert [o.name for o in orphans] == ["000002.ogg"]


def test_partial_chunk_is_visible_to_recovery(tmp_path: Path) -> None:
    v = _chronicle(tmp_path).create_session_vault("s1")
    v.create_track("p1", "t1", {"id": "t1"})
    chunk = v.open_chunk("p1", "t1", 1)
    chunk.write(b"half")
    chunk.sync()
    chunk.abandon()
    assert [p.name for p in v.partial_chunk_files()] == ["000001.ogg.partial"]


def test_track_dir_cannot_be_reused(tmp_path: Path) -> None:
    v = _chronicle(tmp_path).create_session_vault("s1")
    v.create_track("p1", "t1", {"id": "t1"})
    with pytest.raises(FileExistsError):
        v.create_track("p1", "t1", {"id": "t1"})
