"""Generated identifiers. Names and paths are never identities."""

import uuid


def new_id() -> str:
    """Return a new random UUID string for a session, participant, track, or chunk."""
    return str(uuid.uuid4())
