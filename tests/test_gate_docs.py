"""Keep the operator-facing docs honest: commands and check names they cite must exist."""

import re
from pathlib import Path

from historia import cli
from historia.gui.record_page import BANNER
from historia.verify import verify_session  # noqa: F401 - import proves the module exists

DOCS = Path(__file__).resolve().parents[1] / "docs"


def _commands(text: str) -> set[str]:
    return set(re.findall(r"uv run historia (\w+)", text))


def test_documented_cli_commands_exist() -> None:
    parser = cli.build_parser()
    choices = set(parser._subparsers._group_actions[0].choices)  # type: ignore[union-attr]
    for name in ("operator-guide.md", "gate-test.md"):
        cited = _commands((DOCS / name).read_text(encoding="utf-8"))
        assert cited, name
        assert cited <= choices, f"{name} cites unknown commands: {cited - choices}"


def test_launcher_is_a_valid_windows_batch_file() -> None:
    launcher = DOCS.parent / "Historia.cmd"
    raw = launcher.read_bytes()
    assert raw.isascii()  # cmd.exe reads the OEM code page, not UTF-8
    assert b"\n" not in raw.replace(b"\r\n", b"")  # CRLF only: LF breaks goto labels
    text = raw.decode("ascii")
    for label in re.findall(r"goto (\w+)", text):
        assert f"\r\n:{label}\r\n" in text, f"missing label :{label}"
    assert "pythonw.exe" in text and "-m historia" in text
    assert "scripts\\install.ps1" in text and (DOCS.parent / "scripts" / "install.ps1").is_file()


def test_gate_test_cites_real_verify_checks() -> None:
    text = (DOCS / "gate-test.md").read_text(encoding="utf-8")
    source = (Path(cli.__file__).parent / "verify.py").read_text(encoding="utf-8")
    for phrase in (
        "no chunk file shared or overwritten",
        "every track closed with an end time",
        "explicit terminal capture state",
        "playable",
    ):
        assert phrase in text and phrase in source, phrase


def test_banner_words_in_guide_match_the_window() -> None:
    guide = (DOCS / "operator-guide.md").read_text(encoding="utf-8")
    for keyword in (
        "NOT RECORDING",
        "CONNECTED",
        "READY",
        "RECORDING",
        "FINALIZING",
        "CAPTURED",
        "INTERRUPTED",
    ):
        assert keyword in guide
        assert any(keyword in text for _, text in BANNER.values()), keyword
