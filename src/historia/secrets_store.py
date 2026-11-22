"""Bot-token storage: Windows Credential Manager via ``keyring``.

``HISTORIA_BOT_TOKEN`` in the environment takes precedence (for automation). The
token is never written to a file, a manifest, or a log.
"""

from __future__ import annotations

import contextlib
import os

import keyring
import keyring.errors

SERVICE = "historia"
USERNAME = "discord-bot-token"
ENV_VAR = "HISTORIA_BOT_TOKEN"


def get_token() -> str | None:
    env = os.environ.get(ENV_VAR, "").strip()
    if env:
        return env
    try:
        return keyring.get_password(SERVICE, USERNAME)
    except keyring.errors.KeyringError:
        return None


def set_token(token: str) -> None:
    token = token.strip()
    if not token:
        raise ValueError("empty token")
    keyring.set_password(SERVICE, USERNAME, token)


def clear_token() -> None:
    with contextlib.suppress(keyring.errors.PasswordDeleteError):
        keyring.delete_password(SERVICE, USERNAME)
