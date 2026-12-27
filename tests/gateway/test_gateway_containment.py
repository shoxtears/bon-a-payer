"""The launcher of spikes/agent_sdk, with a shell in the place of Claude Code. No API call.

Not marked ``chaos``: it kills only processes it started, and CI is where it runs on Linux.
"""

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

CONTAIN = Path(__file__).parents[2] / "spikes" / "agent_sdk" / "contain.py"

# Holds the lifeline as agent_call does, starts the launcher and waits to be killed.
WORKER = """
import os, subprocess, sys, time
os.mkfifo(sys.argv[2])
held = os.open(sys.argv[2], os.O_RDWR)
subprocess.Popen([sys.executable, sys.argv[1], sys.argv[3], "-c", sys.argv[4]])
time.sleep(60)
"""


def alive(pid: int) -> bool:
    command = ["/bin/ps", "-o", "stat=", "-p", str(pid)]
    state = subprocess.run(command, capture_output=True, text=True).stdout.strip()  # noqa: S603
    return bool(state) and not state.startswith("Z")


def wait_until(condition: Callable[[], bool], seconds: float = 10) -> bool:
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.05)
    return condition()


@pytest.mark.parametrize("contained", [True, False])
def test_killing_the_worker_kills_the_cli_and_its_children(tmp_path: Path, contained: bool) -> None:
    lifeline, spec, grandchild = tmp_path / "lifeline", tmp_path / "spec.json", tmp_path / "pid"
    spec.write_text(
        json.dumps(
            {
                "cli": "/bin/sh",
                "env": {"PATH": "/usr/bin:/bin"},
                "record": str(tmp_path / "child.json"),
                "lifeline": str(lifeline) if contained else None,
            }
        )
    )
    script = f"sleep 60 & echo $! > {grandchild}.tmp && mv {grandchild}.tmp {grandchild}; wait"
    worker = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", WORKER, str(CONTAIN), str(lifeline), str(spec), script]
    )
    pids: list[int] = []
    try:
        assert wait_until(grandchild.exists)
        cli = json.loads((tmp_path / "child.json").read_text())["pid"]
        pids = [cli, int(grandchild.read_text())]
        assert all(map(alive, pids))

        worker.kill()
        worker.wait()

        if contained:
            assert wait_until(lambda: not any(map(alive, pids)))
        else:  # without the lifeline both outlive the worker: the test can tell
            assert not wait_until(lambda: not any(map(alive, pids)), seconds=1)
    finally:
        worker.kill()
        for pid in pids:
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
