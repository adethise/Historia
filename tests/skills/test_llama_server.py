"""Guards against: a model left in video memory after a classification (also when the
worker is killed), and a server that failed to load being used anyway."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from historia.skills.llama_server import LlamaServer, ServerConfig
from historia.skills.local_provider import LocalProvider
from historia.skills.provider import ModelRequest, ProviderError

FAKE = Path(__file__).resolve().parents[1] / "support" / "fake_local_server.py"


def config(tmp_path: Path, *extra: str) -> ServerConfig:
    model = tmp_path / "tiny-model-Q4_K_M.gguf"
    model.write_bytes(b"GGUF")
    return ServerConfig(
        exe=FAKE,
        model=model,
        extra_args=extra,
        log_file=tmp_path / "logs" / "llama-server.log",
        launcher=(sys.executable,),
    )


def alive(pid: int) -> bool:
    out = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False
    ).stdout
    return str(pid) in out


def test_starts_listens_on_loopback_and_stops(tmp_path: Path) -> None:
    c = config(tmp_path)
    assert c.alias == "tiny-model-Q4_K_M"
    with LlamaServer(c) as server:
        cmd = server.command()
        assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
        assert cmd[cmd.index("--alias") + 1] == "tiny-model-Q4_K_M"
        assert "--jinja" in cmd and cmd[cmd.index("--ctx-size") + 1] == "32768"
        assert cmd[cmd.index("--reasoning") + 1] == "off"
        assert "--no-webui" in cmd and "--no-slots" in cmd  # nothing shows the prompt
        r = LocalProvider(server.url).complete(ModelRequest("s", "u", {}, c.alias))
        assert r.model == c.alias
        pid = server.process.pid
    assert server.process is None and not alive(pid)
    assert "fake llama-server" in c.log_file.read_text(encoding="utf-8")
    assert c.describe()["model_file"] == "tiny-model-Q4_K_M.gguf"


def test_a_server_that_dies_while_loading_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ProviderError, match="stopped while loading") as e:
        LlamaServer(config(tmp_path, "--fail")).start()
    assert e.value.fatal


def test_missing_files_are_reported_before_starting(tmp_path: Path) -> None:
    c = config(tmp_path)
    for broken in (
        ServerConfig(exe=tmp_path / "nope.exe", model=c.model),
        ServerConfig(exe=c.exe, model=tmp_path / "nope.gguf"),
    ):
        with pytest.raises(ProviderError, match="not found"):
            LlamaServer(broken).start()


@pytest.mark.skipif(os.name != "nt", reason="job objects are Windows-only")
def test_a_killed_worker_takes_its_server_with_it(tmp_path: Path) -> None:
    """The window's Stop button kills the worker: the model must not stay loaded."""
    c = config(tmp_path)
    script = tmp_path / "worker.py"
    script.write_text(
        "import sys, time\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[2])!r})\n"
        "from pathlib import Path\n"
        "from historia.skills.llama_server import LlamaServer, ServerConfig\n"
        f"c = ServerConfig(exe=Path({str(c.exe)!r}), model=Path({str(c.model)!r}), "
        f"launcher=({sys.executable!r},))\n"
        "s = LlamaServer(c); s.start()\n"
        "print(s.process.pid, flush=True)\n"
        "time.sleep(600)\n",
        encoding="utf-8",
    )
    worker = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
    try:
        child = int(worker.stdout.readline())
        assert alive(child)
    finally:
        worker.kill()  # TerminateProcess, as QProcess.kill does
        worker.wait()
    deadline = time.monotonic() + 10
    while alive(child) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not alive(child)
