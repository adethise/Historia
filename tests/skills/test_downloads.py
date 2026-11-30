"""Model catalog, discovery and verified downloads (ADR 0016, amendment of 2026-11-30).

Guards: a tampered or truncated file used as a model, a download that restarts from
zero after every stop, an archive that writes outside its folder, a download sent to
an unknown host, and a user's own file overwritten.
"""

import hashlib
import io
import os
import zipfile
from pathlib import Path

import pytest

from historia.skills import downloads as D
from historia.skills import model_catalog as C

MB = 1 << 20


class Resp:
    def __init__(self, status: int, data: bytes):
        self.status = status
        self._data = io.BytesIO(data)
        self.closed = False

    def read(self, n: int) -> bytes:
        return self._data.read(n)

    def close(self) -> None:
        self.closed = True


class FakeServer:
    """Serves files by URL; honours ``Range`` unless told not to."""

    def __init__(self, files: dict[str, bytes], *, ranges: bool = True):
        self.files = files
        self.ranges = ranges
        self.calls: list[tuple[str, int]] = []

    def __call__(self, url: str, offset: int) -> Resp:
        self.calls.append((url, offset))
        data = self.files[url]
        if offset and self.ranges:
            return Resp(206, data[offset:])
        return Resp(200, data)


def item(data: bytes, name: str = "m.gguf", sha: str | None = None) -> C.Download:
    url = f"https://huggingface.co/org/repo/resolve/abc/{name}"
    return C.Download(name, url, len(data), sha or hashlib.sha256(data).hexdigest())


@pytest.fixture
def data() -> bytes:
    return os.urandom(3 * MB + 123)


# -- catalog ------------------------------------------------------------------------------


def test_every_catalog_file_is_pinned_to_a_known_https_host() -> None:
    files = [m.download for m in C.MODELS] + list(C.LLAMA_CPP.archives)
    for d in files:
        assert D.allowed(d.url), d.url
        assert len(d.sha256) == 64 and int(d.sha256, 16) >= 0
        assert d.size > 1_000_000
        assert "/resolve/main/" not in d.url  # a fixed revision, not a moving branch
    assert [m.file for m in C.MODELS if m.recommended] == ["Qwen3.6-27B-Q4_K_M.gguf"]
    assert C.by_file(r"D:\x\QWEN3.6-27B-Q4_K_M.GGUF") is C.recommended()
    assert C.by_file("other.gguf") is None


def test_installed_models_and_the_newest_server_are_found(tmp_path: Path) -> None:
    root = tmp_path / "HistoriaModels"
    models = root / "models"
    models.mkdir(parents=True)
    for name in (
        "a-model.gguf",
        "Qwen3.6-27B-Q4_K_M.gguf",
        "big-00001-of-00002.gguf",
        "big-00002-of-00002.gguf",
    ):
        (models / name).write_bytes(b"GGUF")
    for tag in ("b9000", "b12818"):
        (root / "llama.cpp" / tag).mkdir(parents=True)
        (root / "llama.cpp" / tag / "llama-server.exe").write_bytes(b"MZ")
    found = C.find_installed([root, tmp_path / "missing"])
    assert sorted(p.name for p in found.models) == [
        "Qwen3.6-27B-Q4_K_M.gguf",
        "a-model.gguf",
        "big-00001-of-00002.gguf",
    ]
    assert found.server_exe == root / "llama.cpp" / "b12818" / "llama-server.exe"
    assert found.best_model() == models / "Qwen3.6-27B-Q4_K_M.gguf"
    assert C.find_installed([]).best_model() is None


# -- downloads ----------------------------------------------------------------------------


def test_a_download_is_verified_and_recorded(tmp_path: Path, data: bytes) -> None:
    d = item(data)
    server = FakeServer({d.url: data})
    seen: list[int] = []
    dest = D.fetch(
        d, tmp_path / "models" / d.name, open_url=server, progress=lambda a, b: seen.append(a)
    )
    assert dest.read_bytes() == data and seen[-1] == len(data)
    assert D.sidecar(dest).read_text().strip() == d.sha256
    assert not dest.with_name(dest.name + ".part").exists()
    D.fetch(d, dest, open_url=server)  # already there: nothing fetched again
    assert len(server.calls) == 1


def test_a_stopped_download_resumes_where_it_stopped(tmp_path: Path, data: bytes) -> None:
    d = item(data)
    server = FakeServer({d.url: data})
    dest = tmp_path / d.name
    blocks = iter(range(100))
    with pytest.raises(D.DownloadCancelled):
        D.fetch(d, dest, open_url=server, cancelled=lambda: next(blocks) >= 2)
    part = dest.with_name(dest.name + ".part")
    kept = part.stat().st_size
    assert 0 < kept < len(data) and not dest.exists()
    D.fetch(d, dest, open_url=server)
    assert server.calls[-1] == (d.url, kept)
    assert dest.read_bytes() == data


def test_a_server_that_ignores_the_range_restarts_cleanly(tmp_path: Path, data: bytes) -> None:
    d = item(data)
    dest = tmp_path / d.name
    dest.with_name(dest.name + ".part").write_bytes(data[: MB + 7])
    D.fetch(d, dest, open_url=FakeServer({d.url: data}, ranges=False))
    assert dest.read_bytes() == data


def test_a_file_with_the_wrong_checksum_is_never_kept(tmp_path: Path, data: bytes) -> None:
    d = item(data, sha="0" * 64)
    dest = tmp_path / d.name
    with pytest.raises(D.DownloadError, match="checksum"):
        D.fetch(d, dest, open_url=FakeServer({d.url: data}))
    assert not dest.exists() and not dest.with_name(dest.name + ".part").exists()


def test_a_larger_file_than_expected_is_not_kept(tmp_path: Path, data: bytes) -> None:
    d = item(data[:-10], sha=hashlib.sha256(data[:-10]).hexdigest())
    dest = tmp_path / d.name
    with pytest.raises(D.DownloadError, match="larger"):
        D.fetch(d, dest, open_url=FakeServer({d.url: data}))
    assert not dest.exists() and not dest.with_name(dest.name + ".part").exists()


def test_a_user_file_with_the_same_name_is_not_overwritten(tmp_path: Path, data: bytes) -> None:
    d = item(data)
    dest = tmp_path / d.name
    dest.write_bytes(b"my own file")
    with pytest.raises(D.DownloadError, match="move it away"):
        D.fetch(d, dest, open_url=FakeServer({d.url: data}))
    assert dest.read_bytes() == b"my own file"


def test_a_file_downloaded_earlier_is_recognized_without_downloading(
    tmp_path: Path, data: bytes
) -> None:
    d = item(data)
    dest = tmp_path / d.name
    dest.write_bytes(data)
    dest.with_suffix(".sha256").write_text(d.sha256 + "\n")  # the older "model.sha256"
    server = FakeServer({})
    assert D.is_verified(dest, d)
    D.fetch(d, dest, open_url=server)
    assert server.calls == []
    unrecorded = tmp_path / "other" / d.name
    unrecorded.parent.mkdir()
    unrecorded.write_bytes(data)  # right file, never checked: hashed once, not fetched
    D.fetch(d, unrecorded, open_url=server)
    assert server.calls == [] and D.is_verified(unrecorded, d)


def test_only_https_to_known_hosts(tmp_path: Path) -> None:
    assert D.allowed("https://huggingface.co/x")
    assert D.allowed("https://cas-bridge.xethub.hf.co/x")
    assert D.allowed("https://release-assets.githubusercontent.com/x")
    assert not D.allowed("http://huggingface.co/x")
    assert not D.allowed("https://huggingface.co.evil.example/x")
    assert not D.allowed("https://example.com/x")
    with pytest.raises(D.DownloadError, match="refused"):
        D.open_url("https://example.com/model.gguf", 0)


def test_not_enough_space_is_said_before_downloading(
    tmp_path: Path, data: bytes, monkeypatch
) -> None:
    monkeypatch.setattr(D, "free_space", lambda folder: 10)
    d = item(data)
    server = FakeServer({d.url: data})
    with pytest.raises(D.DownloadError, match="not enough free space"):
        D.fetch(d, tmp_path / d.name, open_url=server)
    assert server.calls == []


# -- llama.cpp ----------------------------------------------------------------------------


def zipped(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


def runtime(*archives: bytes) -> tuple[C.Runtime, FakeServer]:
    downloads = []
    files = {}
    for i, a in enumerate(archives):
        d = item(a, name=f"part{i}.zip")
        d = C.Download(
            d.name, f"https://github.com/ggml-org/llama.cpp/releases/download/b1/{d.name}",
            d.size, d.sha256,
        )  # fmt: skip
        downloads.append(d)
        files[d.url] = a
    return C.Runtime("b1", tuple(downloads), "test"), FakeServer(files)


def test_llama_cpp_is_downloaded_and_unzipped_into_its_release_folder(tmp_path: Path) -> None:
    rt, server = runtime(
        zipped({"llama-server.exe": b"MZ", "ggml.dll": b"x"}), zipped({"cudart64_13.dll": b"y"})
    )
    exe = D.install_runtime(rt, tmp_path, open_url=server)
    assert exe == tmp_path / "llama.cpp" / "b1" / "llama-server.exe" and exe.is_file()
    assert (exe.parent / "cudart64_13.dll").is_file()
    assert C.find_installed([tmp_path]).server_exe == exe
    D.install_runtime(rt, tmp_path, open_url=server)  # present: nothing fetched again
    assert len(server.calls) == 2


def test_an_archive_that_writes_outside_its_folder_is_refused(tmp_path: Path) -> None:
    rt, server = runtime(zipped({"llama-server.exe": b"MZ", "../../evil.dll": b"x"}))
    with pytest.raises(D.DownloadError, match="unsafe"):
        D.install_runtime(rt, tmp_path / "root", open_url=server)
    assert not (tmp_path / "evil.dll").exists()
    assert not (tmp_path / "root" / "llama.cpp" / "b1").exists()
