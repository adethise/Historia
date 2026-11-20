"""Check the Discord test setup used by the capture spike and live tests.

Reads HISTORIA_TEST_* values from the environment or the repository's .env, then asks
Discord's REST API (only discord.com) whether each bot token is valid, every bot is in
the test server, the channel is a voice channel there, and each bot may view, connect,
and speak in it. Tokens are never printed.

Usage:  uv run python scripts/check_discord_setup.py
Exit code 0 when every check passes.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://discord.com/api/v10"
USER_AGENT = "DiscordBot (https://github.com/historia-local, 0.0.0)"

VIEW_CHANNEL = 1 << 10
CONNECT = 1 << 20
SPEAK = 1 << 21
ADMINISTRATOR = 1 << 3
VOICE_TYPES = {2: "voice", 13: "stage"}

BOTS = {
    "recorder": ("HISTORIA_TEST_RECORDER_TOKEN", VIEW_CHANNEL | CONNECT),
    "emitter A": ("HISTORIA_TEST_EMITTER_A_TOKEN", VIEW_CHANNEL | CONNECT | SPEAK),
    "emitter B": ("HISTORIA_TEST_EMITTER_B_TOKEN", VIEW_CHANNEL | CONNECT | SPEAK),
}


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
    values.update({k: v for k, v in os.environ.items() if k.startswith("HISTORIA_TEST_")})
    return values


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


def get(token: str, path: str) -> object:
    req = urllib.request.Request(  # noqa: S310 - fixed https URL
        API + path,
        headers={"Authorization": f"Bot {token}", "User-Agent": USER_AGENT},
    )
    for _ in range(3):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                retry = float(json.loads(e.read() or b"{}").get("retry_after", 1.0))
                time.sleep(min(retry, 5.0))
                continue
            try:
                message = json.loads(e.read()).get("message", e.reason)
            except ValueError:
                message = e.reason
            raise ApiError(e.code, str(message)) from None
    raise ApiError(429, "rate limited")


def channel_permissions(
    guild_id: str, roles: list[dict], member: dict, channel: dict, owner_id: str
) -> int:
    """Discord's documented permission computation for one member in one channel."""
    if member["user"]["id"] == owner_id:
        return -1
    by_id = {r["id"]: int(r["permissions"]) for r in roles}
    perms = by_id.get(guild_id, 0)
    for rid in member.get("roles", []):
        perms |= by_id.get(rid, 0)
    if perms & ADMINISTRATOR:
        return -1
    overwrites = {o["id"]: o for o in channel.get("permission_overwrites", [])}
    everyone = overwrites.get(guild_id)
    if everyone:
        perms = (perms & ~int(everyone["deny"])) | int(everyone["allow"])
    allow = deny = 0
    for rid in member.get("roles", []):
        o = overwrites.get(rid)
        if o:
            allow |= int(o["allow"])
            deny |= int(o["deny"])
    perms = (perms & ~deny) | allow
    own = overwrites.get(member["user"]["id"])
    if own:
        perms = (perms & ~int(own["deny"])) | int(own["allow"])
    return perms


def names(bits: int) -> str:
    labels = [(VIEW_CHANNEL, "View Channel"), (CONNECT, "Connect"), (SPEAK, "Speak")]
    return ", ".join(n for b, n in labels if bits & b)


def main() -> int:
    env = load_env(Path(__file__).resolve().parents[1] / ".env")
    failures: list[str] = []

    def check(ok: bool, label: str, detail: str = "") -> bool:
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}{(' - ' + detail) if detail else ''}")
        if not ok:
            failures.append(label)
        return ok

    guild_id = env.get("HISTORIA_TEST_GUILD_ID", "")
    channel_id = env.get("HISTORIA_TEST_CHANNEL_ID", "")
    print("Configuration")
    check(guild_id.isdigit(), "server ID is a numeric snowflake")
    check(channel_id.isdigit(), "voice channel ID is a numeric snowflake")

    bot_ids: dict[str, str] = {}
    guild_info: dict | None = None
    channel: dict | None = None
    roles: list[dict] = []

    for label, (key, needed) in BOTS.items():
        print(f"\n{label.capitalize()} bot ({key})")
        token = env.get(key, "")
        if not check(bool(token), "token present"):
            continue
        try:
            me = get(token, "/users/@me")
        except ApiError as e:
            check(False, "token accepted by Discord", str(e))
            continue
        check(True, "token accepted by Discord", f"{me['username']} (id {me['id']})")
        check(bool(me.get("bot")), "account is a bot")
        bot_ids[label] = me["id"]

        try:
            guilds = get(token, "/users/@me/guilds")
        except ApiError as e:
            check(False, "can list servers", str(e))
            continue
        in_guild = any(g["id"] == guild_id for g in guilds)
        server_names = {g["id"]: g["name"] for g in guilds}
        if not check(
            in_guild, "is a member of the test server", f"member of {len(guilds)} server(s)"
        ):
            continue
        print(f"         server: {server_names[guild_id]}")

        try:
            if guild_info is None:
                guild_info = get(token, f"/guilds/{guild_id}")
                roles = get(token, f"/guilds/{guild_id}/roles")
            ch = get(token, f"/channels/{channel_id}")
        except ApiError as e:
            check(False, "can see the voice channel", str(e))
            continue
        if channel is None:
            channel = ch
        kind = VOICE_TYPES.get(ch.get("type"))
        check(ch.get("guild_id") == guild_id, "channel belongs to the test server")
        check(
            kind == "voice",
            "channel is a voice channel",
            f"'{ch.get('name')}' is {kind or 'type ' + str(ch.get('type'))}",
        )

        try:
            member = get(token, f"/guilds/{guild_id}/members/{me['id']}")
        except ApiError as e:
            check(False, "can read its own server membership", str(e))
            continue
        perms = channel_permissions(guild_id, roles, member, ch, guild_info["owner_id"])
        have = needed if perms == -1 else perms & needed
        missing = needed & ~have
        check(
            missing == 0,
            f"has {names(needed)} in the channel",
            f"missing {names(missing)}" if missing else "",
        )

    print("\nCross-checks")
    check(len(bot_ids) == 3, "all three tokens resolved to bots")
    check(len(set(bot_ids.values())) == len(bot_ids), "the three bots are distinct accounts")

    print()
    if failures:
        print(f"{len(failures)} check(s) failed.")
        return 1
    print("All checks passed. Voice join and DAVE receive are tested by the capture spike.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
