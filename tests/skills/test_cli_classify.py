"""The command line drives the same engine; no key ever appears in arguments or output."""

import json
from pathlib import Path

import pytest

from historia import cli
from historia.core.clock import FakeClock
from historia.skills import anthropic_provider, text_consent
from historia.skills.classify.run import list_runs
from tests.support.fake_model import FakeModel
from tests.support.review import scripted_session


@pytest.fixture
def session(tmp_path: Path, monkeypatch):
    chronicle, vault = scripted_session(
        tmp_path, [("Alice", "la porte est verrouillée"), ("Bob", "je frappe")]
    )
    everyone = {p["id"]: True for p in vault.read_manifest()["participants"]}
    text_consent.record(vault, FakeClock(), "anthropic", everyone, "Op")
    monkeypatch.setattr(cli, "get_api_key", lambda: "sk-" + "ant-" + "k" * 30)
    return chronicle, vault


def run(chronicle, vault, *extra: str) -> int:
    return cli.main(
        ["classify", "--chronicle", str(chronicle.root), "--session", vault.id, "--by", "Op"]
        + list(extra)
    )


def fake(monkeypatch, model: FakeModel) -> FakeModel:
    def make(key: str) -> FakeModel:
        assert key.startswith("sk-")
        return model

    make.name = "anthropic"  # type: ignore[attr-defined]
    monkeypatch.setattr(anthropic_provider, "AnthropicProvider", make)
    return model


def test_classify_reports_progress_cost_and_writes_the_projection(
    session, monkeypatch, capsys
) -> None:
    chronicle, vault = session
    fake(monkeypatch, FakeModel())
    assert run(chronicle, vault) == 0
    out = capsys.readouterr().out
    assert "progress: 100.0% | 1/1 windows, $0.01" in out
    assert "completed: 2 line(s)" in out and "kkk" not in out
    assert "verrouillée" not in out  # no speech in console output
    labels = (vault.root / "transcript/labels.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(labels) == 2 and json.loads(labels[0])["status"] == "labelled"


def test_estimate_sends_nothing(session, monkeypatch, capsys) -> None:
    chronicle, vault = session
    model = fake(monkeypatch, FakeModel())
    assert run(chronicle, vault, "--estimate") == 0
    assert "nothing was sent" in capsys.readouterr().out
    assert model.requests == [] and list_runs(vault) == []


def test_failures_have_a_clear_message_and_exit_code(session, monkeypatch, capsys) -> None:
    chronicle, vault = session
    fake(monkeypatch, FakeModel(lambda r, n: "{}"))
    assert run(chronicle, vault) == 1
    assert "WARNING: 1 window(s) failed" in capsys.readouterr().out
    assert not (vault.root / "transcript/labels.jsonl").exists()
    nobody = {p["id"]: False for p in vault.read_manifest()["participants"]}
    text_consent.record(vault, FakeClock(), "anthropic", nobody, "Op")
    assert run(chronicle, vault) == 3
    assert "ERROR: nobody in this session has agreed" in capsys.readouterr().out


def test_a_missing_key_is_reported_before_anything_is_written(session, monkeypatch, capsys):
    chronicle, vault = session
    monkeypatch.setattr(cli, "get_api_key", lambda: None)
    assert run(chronicle, vault) == 3
    assert "no Anthropic API key" in capsys.readouterr().out
    assert list_runs(vault) == []
