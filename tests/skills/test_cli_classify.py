"""The command line drives the same engine with a local model; nothing needs agreement
to leave the computer, because nothing leaves it."""

import json
from pathlib import Path

import pytest

from historia import cli
from historia.settings import Settings, SettingsStore
from historia.skills.classify.run import list_runs
from tests.support.fake_local_server import FakeLocalServer
from tests.support.review import scripted_session


@pytest.fixture
def session(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))  # never the real settings
    chronicle, vault = scripted_session(
        tmp_path, [("Alice", "la porte est verrouillée"), ("Bob", "je frappe")]
    )
    return chronicle, vault


def run(chronicle, vault, *extra: str) -> int:
    return cli.main(
        ["classify", "--chronicle", str(chronicle.root), "--session", vault.id, "--by", "Op"]
        + list(extra)
    )


def test_classify_with_a_running_local_server(session, capsys) -> None:
    chronicle, vault = session
    with FakeLocalServer("local-model-Q4") as server:
        assert run(chronicle, vault, "--server-url", server.url) == 0
        sent = json.dumps(server.requests, ensure_ascii=False)
    out = capsys.readouterr().out
    assert "Nothing leaves this computer" in out
    assert "progress: 100.0% | 1/1 parts, about 0:00:00 left" in out
    assert "completed: 2 line(s)" in out and "verrouillée" not in out
    assert "verrouillée" in sent  # without any recorded agreement: it stayed local
    (meta,) = list_runs(vault)
    assert meta["model"] == "local-model-Q4" and meta["provider"]["provider"] == "local"
    assert meta["input"]["text_left_the_computer"] is False
    assert meta["input"]["withheld_line_ids"] == [] and meta["cost_usd"] == 0.0
    assert meta["provider"]["server"]["n_ctx"] == 32768
    labels = (vault.root / "transcript/labels.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(labels) == 2


def test_the_window_settings_are_used_when_no_argument_is_given(session) -> None:
    chronicle, vault = session
    with FakeLocalServer("from-settings") as server:
        SettingsStore().save(Settings(llm_server_url=server.url))
        assert run(chronicle, vault) == 0
    assert list_runs(vault)[0]["model"] == "from-settings"


def test_estimate_starts_no_model(session, capsys) -> None:
    chronicle, vault = session
    assert run(chronicle, vault, "--estimate") == 0
    assert "tokens to generate" in capsys.readouterr().out
    assert list_runs(vault) == []


def test_failures_have_a_clear_message_and_exit_code(session, capsys) -> None:
    chronicle, vault = session
    with FakeLocalServer(reply=lambda body: (200, "stop", "{}")) as server:
        assert run(chronicle, vault, "--server-url", server.url) == 1
        url = server.url
    assert "WARNING: 1 window(s) failed" in capsys.readouterr().out
    assert not (vault.root / "transcript/labels.jsonl").exists()
    assert run(chronicle, vault, "--server-url", url) == 3  # nothing listens any more
    assert "no model is loaded" in capsys.readouterr().out
    assert run(chronicle, vault) == 3  # nothing configured
    assert "choose a model file" in capsys.readouterr().out
    assert run(chronicle, vault, "--server-url", "http://example.com:8080") == 3
    assert "only a model server on this computer" in capsys.readouterr().out
    assert len(list_runs(vault)) == 1


def test_resume_must_use_the_same_model(session, capsys) -> None:
    chronicle, vault = session
    with FakeLocalServer("first", reply=lambda body: (200, "stop", "{}")) as server:
        run(chronicle, vault, "--server-url", server.url)
    run_id = list_runs(vault)[0]["id"]
    with FakeLocalServer("second") as server:
        assert run(chronicle, vault, "--server-url", server.url, "--resume", run_id) == 3
    assert "used the model first" in capsys.readouterr().out
    with FakeLocalServer("first") as server:
        assert run(chronicle, vault, "--server-url", server.url, "--resume", run_id) == 0


def test_eval_discourse_runs_locally(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "discourse"
    with FakeLocalServer() as server:
        code = cli.main(["eval-discourse", "--fixtures", str(fixtures), "--server-url", server.url])
        assert len(server.requests) == 2  # two windows, nothing sent elsewhere
    assert code == 1  # the fake model is no classifier
    assert "fake-local: FAILED" in capsys.readouterr().out
