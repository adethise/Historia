"""Secret detection and redaction shared by logging and the repository leak test.

Discord bot tokens are three base64url segments separated by dots: the encoded bot
user ID, a timestamp, and an HMAC. The pattern errs on the side of matching too much.
"""

import re

DISCORD_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{23,28}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,40}")

REDACTED = "[REDACTED]"


def find_secrets(text: str) -> list[str]:
    """Return every substring of ``text`` that looks like a Discord bot token."""
    return DISCORD_TOKEN_RE.findall(text)


def redact(text: str) -> str:
    """Replace anything that looks like a Discord bot token with ``[REDACTED]``."""
    return DISCORD_TOKEN_RE.sub(REDACTED, text)
