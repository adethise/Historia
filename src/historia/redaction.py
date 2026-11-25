"""Secret detection and redaction shared by logging and the repository leak test.

Discord bot tokens are three base64url segments separated by dots: the encoded bot
user ID, a timestamp, and an HMAC. Model-provider API keys start with a fixed prefix.
The patterns err on the side of matching too much.
"""

import re

DISCORD_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{23,28}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,40}")

API_KEY_RE = re.compile(r"sk-(?:ant|proj)-[A-Za-z0-9_-]{20,}")

REDACTED = "[REDACTED]"


def find_secrets(text: str) -> list[str]:
    """Return every substring of ``text`` that looks like a bot token or an API key."""
    return DISCORD_TOKEN_RE.findall(text) + API_KEY_RE.findall(text)


def redact(text: str) -> str:
    """Replace anything that looks like a bot token or an API key with ``[REDACTED]``."""
    return API_KEY_RE.sub(REDACTED, DISCORD_TOKEN_RE.sub(REDACTED, text))
