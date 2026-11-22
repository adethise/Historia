"""Guards against the failure mode: a bot token committed to the repository or logged.

The scan covers every file git would commit (tracked plus untracked-but-not-ignored),
so it catches a token before the commit, not after.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from historia.redaction import REDACTED, find_secrets, redact

REPO_ROOT = Path(__file__).resolve().parents[1]

# Built by concatenation so this file never contains a token-shaped literal.
FAKE_TOKEN = "M" + "a" * 25 + "." + "b" * 6 + "." + "c" * 30


def test_pattern_matches_token_shape() -> None:
    assert find_secrets(f"token={FAKE_TOKEN} trailing") == [FAKE_TOKEN]


def test_pattern_ignores_ordinary_dotted_text() -> None:
    assert find_secrets("historia.core.models v0.1.2 example.com 2026-11-20T10:00:00Z") == []


def test_redact_removes_token() -> None:
    redacted = redact(f"connecting with {FAKE_TOKEN}")
    assert FAKE_TOKEN not in redacted
    assert REDACTED in redacted


def _committable_files() -> list[Path]:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git not available")
    out = subprocess.run(
        [git, "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    ).stdout
    return [REPO_ROOT / p for p in out.decode("utf-8").split("\0") if p]


def test_no_token_shaped_strings_in_committable_files() -> None:
    offenders = []
    for path in _committable_files():
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary fixtures cannot hold a pasted token in readable form
        if find_secrets(text):
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == [], f"token-shaped strings found in: {offenders}"


def test_env_files_are_not_committable() -> None:
    names = {p.name for p in _committable_files()}
    assert ".env" not in names
