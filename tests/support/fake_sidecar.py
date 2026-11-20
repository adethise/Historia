"""A stand-in for sidecar/src/main.mjs that speaks the same protocol, without Discord.

Usage: python fake_sidecar.py <scenario>
  normal         log in, list, join (Alice "1", Bob "2"), stream audio for subscribed users
  crash          like normal, but exit abruptly once 50 packets have been sent
  late_joiner    like normal, and Carol "3" joins 1 s after the first subscribe
Accepted token: "test-token". Writes a token-shaped string to stderr once, so the
supervisor's redaction can be tested.
"""

import base64
import json
import sys
import threading
import time

SCENARIO = sys.argv[1] if len(sys.argv) > 1 else "normal"
FAKE_TOKEN = "M" + "a" * 25 + "." + "b" * 6 + "." + "c" * 30
# A real 20 ms CELT frame would need an encoder; the silence frame is valid Opus.
FRAME = base64.b64encode(bytes([0xF8, 0xFF, 0xFE])).decode()

lock = threading.Lock()
subscribed: set[str] = set()
joined = threading.Event()
logged_in = False
sent = 0


def out(obj):
    with lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def now() -> str:
    return str(time.perf_counter_ns())


def streamer():
    global sent
    seq = {"1": 100, "2": 500, "3": 900}
    first = None
    while True:
        time.sleep(0.02)
        if not joined.is_set():
            continue
        with lock:
            users = sorted(subscribed)
        if users and first is None:
            first = time.monotonic()
            if SCENARIO == "late_joiner":
                threading.Timer(
                    1.0,
                    lambda: out(
                        {
                            "type": "member_joined",
                            "user_id": "3",
                            "display_name": "Carol",
                            "is_bot": False,
                            "t_ns": now(),
                        }
                    ),
                ).start()
        for u in users:
            s = seq[u]
            out(
                {
                    "type": "opus",
                    "user_id": u,
                    "ssrc": int(u) * 11,
                    "seq": s & 0xFFFF,
                    "rtp": (s * 960) & 0xFFFFFFFF,
                    "t_ns": now(),
                    "data": FRAME,
                }
            )
            seq[u] = s + 1
            sent += 1
        # Unsubscribed users "talk" too; the sidecar must not forward them.
        if SCENARIO == "crash" and sent >= 50:
            sys.stderr.write("simulated crash\n")
            sys.stderr.flush()
            import os

            os._exit(3)


def handle(msg):
    global logged_in
    cmd, rid = msg.get("cmd"), msg.get("id")
    if cmd == "hello":
        if msg.get("token") != "test-token":
            return out(
                {
                    "id": rid,
                    "type": "error",
                    "code": "auth_failed",
                    "message": "An invalid token was provided.",
                }
            )
        logged_in = True
        sys.stderr.write(f"debug line containing {FAKE_TOKEN}\n")
        sys.stderr.flush()
        return out(
            {
                "id": rid,
                "type": "ready",
                "protocol": 1,
                "bot": {"id": "999", "username": "FakeBot", "tag": "FakeBot#0001"},
                "application_id": "999",
                "invite_url": "https://discord.com/oauth2/authorize?client_id=999",
                "versions": {"node": "fake", "@discordjs/voice": "fake"},
            }
        )
    if not logged_in and cmd not in ("ping", "shutdown"):
        return out({"id": rid, "type": "error", "code": "not_logged_in"})
    if cmd == "ping":
        return out({"id": rid, "type": "pong", "t_ns": now()})
    if cmd == "list_guilds":
        return out({"id": rid, "type": "guilds", "guilds": [{"id": "g1", "name": "Table"}]})
    if cmd == "list_channels":
        return out(
            {
                "id": rid,
                "type": "channels",
                "guild_id": msg["guild_id"],
                "channels": [
                    {
                        "id": "c1",
                        "name": "Voice",
                        "can_connect": True,
                        "members": [{"user_id": "1", "display_name": "Alice", "is_bot": False}],
                    },
                    {"id": "c2", "name": "Locked", "can_connect": False, "members": []},
                ],
            }
        )
    if cmd == "join":
        if msg["channel_id"] != "c1":
            return out({"id": rid, "type": "join_failed", "reason": "no permission"})
        joined.set()
        return out(
            {
                "id": rid,
                "type": "joined",
                "guild_id": "g1",
                "guild_name": "Table",
                "channel_id": "c1",
                "channel_name": "Voice",
                "t_ns": now(),
                "members": [
                    {"user_id": "1", "display_name": "Alice", "is_bot": False},
                    {"user_id": "2", "display_name": "Bob", "is_bot": False},
                ],
            }
        )
    if cmd == "subscribe":
        with lock:
            subscribed.add(str(msg["user_id"]))
        sys.stderr.write(f"subscribed {msg['user_id']}\n")
        sys.stderr.flush()
        return out({"id": rid, "type": "subscribed", "user_id": msg["user_id"]})
    if cmd == "unsubscribe":
        with lock:
            subscribed.discard(str(msg["user_id"]))
        return out({"id": rid, "type": "unsubscribed", "user_id": msg["user_id"]})
    if cmd == "leave":
        joined.clear()
        with lock:
            subscribed.clear()
        return out({"id": rid, "type": "left"})
    if cmd == "shutdown":
        out({"id": rid, "type": "bye"})
        sys.exit(0)
    return out({"id": rid, "type": "error", "code": "unknown_command"})


def main():
    threading.Thread(target=streamer, daemon=True).start()
    for line in sys.stdin:
        if line.strip():
            handle(json.loads(line))


if __name__ == "__main__":
    main()
