"""Classify…: installed models are found, and the tested ones can be downloaded."""

import hashlib
import io
import os
import zipfile
from pathlib import Path

from historia.gui import model_download_dialog as M
from historia.skills import model_catalog as C
from tests.gui import test_discourse_page as discourse
from tests.gui.test_discourse_page import open_window
from tests.skills.test_downloads import FakeServer

world = discourse.world  # the same Chronicle fixture


def test_installed_models_and_server_are_filled_in(qtbot, services, world, tmp_path) -> None:
    chronicle, _, _ = world
    root = tmp_path / "HistoriaModels"
    (root / "models").mkdir(parents=True)
    for name in ("gemma-4-12b-it-Q4_K_M.gguf", "Qwen3.6-27B-Q4_K_M.gguf", "mine.gguf"):
        (root / "models" / name).write_bytes(b"GGUF")
    exe = root / "llama.cpp" / "b12818" / "llama-server.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    services.model_roots = lambda: [root]
    w = open_window(qtbot, services, chronicle)
    dialog = w.discourse_page.open_classify()
    assert dialog.model_file.currentText() == str(root / "models" / "Qwen3.6-27B-Q4_K_M.gguf")
    assert dialog.server_exe.text() == str(exe)
    assert dialog.model_file.count() == 3
    assert dialog.model_note.text().startswith("Tested: Recommended")
    dialog.model_file.setCurrentText(str(root / "models" / "mine.gguf"))
    assert "Not one of the tested models" in dialog.model_note.text()
    dialog.reject()
    w.close()


def _fake_catalog(monkeypatch, tmp_path: Path) -> FakeServer:
    """A tiny llama.cpp and one recommended model, served by a fake server."""
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as z:
        z.writestr("llama-server.exe", b"MZ")
    archive, model = zbuf.getvalue(), os.urandom(2_500_000)

    def dl(name: str, data: bytes, host: str) -> C.Download:
        return C.Download(
            name, f"https://{host}/{name}", len(data), hashlib.sha256(data).hexdigest()
        )

    rt = C.Runtime("b1", (dl("llama.zip", archive, "github.com"),), "test runtime")
    m = C.CatalogModel(
        "tiny", "Tiny model", "Recommended: test.", 1, dl("Tiny-Q4.gguf", model, "huggingface.co"),
        recommended=True,
    )  # fmt: skip
    monkeypatch.setattr(C, "LLAMA_CPP", rt)
    monkeypatch.setattr(C, "MODELS", (m,))
    monkeypatch.setattr(
        M,
        "ITEMS",
        (
            M.Item("llama.cpp", "llama.cpp b1", rt.size, rt.note),
            M.Item("tiny", m.title, m.download.size, m.note, True),
        ),
    )
    return FakeServer({rt.archives[0].url: archive, m.download.url: model})


def test_download_then_the_classify_dialog_uses_the_files(
    qtbot, services, world, dialogs, tmp_path, monkeypatch
) -> None:
    chronicle, _, _ = world
    server = _fake_catalog(monkeypatch, tmp_path)
    services.open_url = server
    w = open_window(qtbot, services, chronicle)
    classify = w.discourse_page.open_classify()
    assert classify.model_file.currentText() == "" and "Download" in classify.model_note.text()
    dl = classify.open_download()
    root = tmp_path / "HistoriaModels"  # the services' default download folder
    assert dl.folder.text() == str(root)
    assert [i.title for i in dl.chosen()] == ["llama.cpp b1", "Tiny model"]
    dialogs["confirm"] = False
    dl.download()
    assert server.calls == []  # declined: nothing fetched
    dialogs["confirm"] = True
    dl.download()
    qtbot.waitUntil(lambda: not dl.running, timeout=30_000)
    assert dl.status.text().startswith("Done"), dl.status.text()
    assert classify.model_file.currentText() == str(root / "models" / "Tiny-Q4.gguf")
    assert classify.server_exe.text() == str(root / "llama.cpp" / "b1" / "llama-server.exe")
    assert services.settings.load().llm_models_root == str(root)
    assert dl.chosen() == [] and not dl.download_button.isEnabled()
    dl.reject()
    classify.reject()
    w.close()


def test_no_download_while_connected_to_a_voice_channel(
    qtbot, services, world, dialogs, tmp_path, monkeypatch
) -> None:
    chronicle, _, _ = world
    services.open_url = server = _fake_catalog(monkeypatch, tmp_path)
    w = open_window(qtbot, services, chronicle)
    w.discourse_page.recording_active = lambda: True
    dl = w.discourse_page.open_classify().open_download()
    dl.download()
    assert "Not while connected to a voice channel" in dl.status.text()
    assert server.calls == [] and not dl.running
    w.close()


def test_a_stop_keeps_what_was_downloaded_for_later(
    qtbot, services, world, dialogs, tmp_path, monkeypatch
) -> None:
    chronicle, _, _ = world
    server = _fake_catalog(monkeypatch, tmp_path)

    def stop_during_the_model(url: str, offset: int):
        if url.endswith(".gguf"):
            dl.stop()
        return server(url, offset)

    services.open_url = stop_during_the_model
    w = open_window(qtbot, services, chronicle)
    dl = w.discourse_page.open_classify().open_download()
    dl.download()
    qtbot.waitUntil(lambda: not dl.running, timeout=30_000)
    assert dl.status.text().startswith("Stopped"), dl.status.text()
    states = [dl.table.item(r, 2).text() for r in range(dl.table.rowCount())]
    assert states[0] == "installed" and states[1] in ("partly downloaded", "")
    w.close()
