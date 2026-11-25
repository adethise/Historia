"""Who sits at the table: game master, players, and the characters they play (ADR 0015).

``<Chronicle>/table/roles.jsonl`` holds append-only snapshots; the last one is current.
People are keyed by their stable Discord user ID, because participant IDs are per
session. This is reading help for the model, typed by a person. It is not canon, and a
run records the seats it used, so a later change never rewrites an earlier run.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from historia.core.clock import Clock, iso_utc
from historia.core.ids import new_id
from historia.skills.classify.prompt import Seat
from historia.storage.chronicle import Chronicle
from historia.storage.journal import append_jsonl, read_jsonl

TABLE_DIR = "table"
ROLES_FILE = "roles.jsonl"
SCHEMA_VERSION = 1
ROLES = ("gm", "player", "unknown")


class TableError(Exception):
    pass


@dataclass(frozen=True)
class Role:
    role: str = "unknown"
    characters: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"role": self.role, "characters": list(self.characters)}


def load_roles(chronicle: Chronicle) -> dict[str, Role]:
    """discord user id -> role, from the latest snapshot."""
    records = read_jsonl(chronicle.root / TABLE_DIR / ROLES_FILE).records
    if not records:
        return {}
    return {
        uid: Role(d.get("role", "unknown"), tuple(d.get("characters") or ()))
        for uid, d in records[-1].get("people", {}).items()
    }


def save_roles(chronicle: Chronicle, clock: Clock, roles: Mapping[str, Role], author: str) -> bool:
    """Append a snapshot of everyone if something changed. People from earlier sessions
    who are not in ``roles`` keep their role."""
    author = author.strip()
    if not author:
        raise TableError("saving who plays whom needs a name")
    for r in roles.values():
        if r.role not in ROLES:
            raise TableError(f"unknown role {r.role!r}")
    before = load_roles(chronicle)
    merged = before | {u: Role(r.role, clean_names(r.characters)) for u, r in roles.items()}
    if merged == before:
        return False
    path = chronicle.root / TABLE_DIR / ROLES_FILE
    path.parent.mkdir(exist_ok=True)
    append_jsonl(
        path,
        {
            "schema_version": SCHEMA_VERSION,
            "id": new_id(),
            "utc": iso_utc(clock.utc_now()),
            "author": author,
            "people": {u: r.to_dict() for u, r in merged.items()},
        },
    )
    return True


def clean_names(names: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(n for n in (" ".join(x.split()) for x in names) if n))


def seats(manifest: Mapping[str, Any], roles: Mapping[str, Role], include: set[str]) -> list[Seat]:
    """Seats of the participants in ``include``, in manifest order."""
    out = []
    for p in manifest.get("participants", []):
        if p["id"] in include:
            role = roles.get(p.get("discord_user_id", ""), Role())
            out.append(Seat(p["id"], role.role, role.characters))
    return out
