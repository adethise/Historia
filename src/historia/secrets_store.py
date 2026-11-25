"""Secret storage: Windows Credential Manager via ``keyring``.

Two secrets: the Discord bot token and the Anthropic API key (ADR 0015). The
environment (``HISTORIA_BOT_TOKEN``, ``ANTHROPIC_API_KEY``) takes precedence, for
automation. Secrets are never written to a file, a manifest, a log, or a command line.
"""

from __future__ import annotations

import contextlib
import os

import keyring
import keyring.errors

SERVICE = "historia"
USERNAME = "discord-bot-token"
ENV_VAR = "HISTORIA_BOT_TOKEN"
API_KEY_USERNAME = "anthropic-api-key"
API_KEY_ENV_VAR = "ANTHROPIC_API_KEY"


def _get(username: str, env_var: str) -> str | None:
    env = os.environ.get(env_var, "").strip()
    if env:
        return env
    try:
        return keyring.get_password(SERVICE, username)
    except keyring.errors.KeyringError:
        return None


def _set(username: str, secret: str, what: str) -> None:
    secret = secret.strip()
    if not secret:
        raise ValueError(f"empty {what}")
    keyring.set_password(SERVICE, username, secret)


def _clear(username: str) -> None:
    with contextlib.suppress(keyring.errors.PasswordDeleteError):
        keyring.delete_password(SERVICE, username)


def get_token() -> str | None:
    return _get(USERNAME, ENV_VAR)


def set_token(token: str) -> None:
    _set(USERNAME, token, "token")


def clear_token() -> None:
    _clear(USERNAME)


def get_api_key() -> str | None:
    return _get(API_KEY_USERNAME, API_KEY_ENV_VAR)


def set_api_key(key: str) -> None:
    _set(API_KEY_USERNAME, key, "API key")


def clear_api_key() -> None:
    _clear(API_KEY_USERNAME)
