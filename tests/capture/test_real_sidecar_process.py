"""The real Node sidecar process, without logging in to Discord.

Guards: an orphaned sidecar staying in a voice channel after the app dies, and
commands being accepted before authentication.
"""

import subprocess
import time

import pytest

from historia.capture.discord import default_sidecar_command
from historia.capture.sidecar import SidecarError, SidecarProcess

try:
    COMMAND = default_sidecar_command()
except SidecarError:
    pytest.skip("Node sidecar not installed", allow_module_level=True)


def test_ping_works_and_commands_need_login() -> None:
    events: list[dict] = []
    proc = SidecarProcess(COMMAND, events.append)
    proc.start()
    try:
        clock = proc.measure_clock(samples=3)
        assert abs(clock.offset_ns) < 50_000_000  # both QPC; generous for CI noise
        with pytest.raises(SidecarError) as err:
            proc.request("list_guilds", timeout=10)
        assert err.value.code == "not_logged_in"
        with pytest.raises(SidecarError) as err:
            proc.request("no_such_command", timeout=10)
        assert err.value.code == "unknown_command"
    finally:
        proc.close()
    assert events[-1] == {"type": "process_exit", "returncode": 0, "expected": True}


def test_sidecar_exits_when_parent_pipe_closes() -> None:
    p = subprocess.Popen(
        COMMAND,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,  # noqa: S603
        stderr=subprocess.DEVNULL,
    )
    time.sleep(0.5)
    assert p.stdin is not None
    p.stdin.close()  # what happens when the Python app dies
    assert p.wait(timeout=10) == 0
