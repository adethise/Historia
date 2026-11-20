"""CLI: Chronicle creation and a scripted headless recording through the fake sidecar."""

import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from historia import cli
from historia.storage.chronicle import Chronicle

FAKE = str(Path(__file__).resolve().parent / "support" / "fake_sidecar.py")


def test_chronicle_new(tmp_path: Path) -> None:
    assert (
        cli.main(["chronicle", str(tmp_path / "thousands"), "--name", "Strength of Thousands"]) == 0
    )
    assert Chronicle.open(tmp_path / "thousands").name == "Strength of Thousands"


def test_record_without_token_explains(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cli.main(["chronicle", str(tmp_path / "c"), "--name", "C"])
    monkeypatch.setattr(cli, "get_token", lambda: None)
    with pytest.raises(SystemExit, match="token set"):
        cli.main(["record", "--chronicle", str(tmp_path / "c"), "--title", "S"])


def test_recover_command_reports_nothing_to_do(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(["chronicle", str(tmp_path / "c"), "--name", "C"])
    assert cli.main(["recover", "--chronicle", str(tmp_path / "c")]) == 0
    assert "No sessions need recovery." in capsys.readouterr().out


def _scripted(answers: list[object]) -> Iterator[str]:
    for a in answers:
        if isinstance(a, float):
            time.sleep(a)
            continue
        yield str(a)


def test_headless_record_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    chronicle = tmp_path / "c"
    cli.main(["chronicle", str(chronicle), "--name", "C"])
    monkeypatch.setenv(cli.SIDECAR_ENV, json.dumps([sys.executable, "-u", FAKE, "normal"]))
    monkeypatch.setattr(cli, "get_token", lambda: "test-token")
    # Alice yes, Bob no, Enter to start, list once, record ~1.5 s, stop.
    answers = _scripted(["y", "n", "", 0.8, "l", 0.7, "stop"])
    monkeypatch.setattr(cli, "ask", lambda prompt: next(answers))
    code = cli.main(
        [
            "record",
            "--chronicle",
            str(chronicle),
            "--title",
            "Night 1",
            "--guild",
            "g1",
            "--channel",
            "c1",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Final state: CAPTURED" in out
    assert "RECORDING" in out
    summary = Chronicle.open(chronicle).list_sessions()
    assert [(s.title, s.state) for s in summary] == [("Night 1", "captured")]
