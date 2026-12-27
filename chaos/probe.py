"""The probe inside a worker process. It strikes once, at the point the run's plan names."""

import asyncio
import json
import os
import signal
import time
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

from bap.workflow.probes import Probe

# Files in the lane's directory that the harness and the worker tell each other with.
PLAN = "plan.json"
STRUCK = "struck"
DELIVERED = "delivered"
READS = "reads.json"
GAVE_UP = "gave_up"
HOLD_FOR = 20.0


def arm(directory: Path, plan: Mapping[str, object]) -> None:
    for name in (STRUCK, DELIVERED, READS, GAVE_UP):
        (directory / name).unlink(missing_ok=True)
    partial = directory / f"{PLAN}.part"
    partial.write_text(json.dumps(plan))
    partial.replace(directory / PLAN)


def fail_reads(directory: Path, how: str, seconds: float) -> None:
    partial = directory / f"{READS}.part"
    partial.write_text(json.dumps({"how": how, "until": time.time() + seconds}))
    partial.replace(directory / READS)


def kill_this_process() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


def probe_of(directory: Path) -> Probe:
    reached: Counter[tuple[str, str]] = Counter()

    async def probe(point: str) -> None:
        try:
            plan = json.loads((directory / PLAN).read_text())
        except FileNotFoundError:
            return
        if point != plan.get("point") or (directory / STRUCK).exists():
            return
        reached[plan["run"], point] += 1
        if reached[plan["run"], point] != plan["occurrence"]:
            return
        loop = asyncio.get_running_loop()
        match plan["action"]:
            case "kill" if plan["after"]:
                loop.call_later(plan["after"], _strike_and_kill, directory)
            case "kill":
                _strike_and_kill(directory)
            case "deliver" if plan["after"]:
                loop.call_later(plan["after"], (directory / STRUCK).touch)
            case "deliver":
                # The run stays at this point until the second copy has arrived.
                (directory / STRUCK).touch()
                # A probe that raised would be one more fault, so giving up is only written down.
                try:
                    async with asyncio.timeout(HOLD_FOR):
                        while not (directory / DELIVERED).exists():
                            await asyncio.sleep(0.02)
                except TimeoutError:
                    (directory / GAVE_UP).touch()
            case "reads":
                if plan["after"]:
                    await asyncio.sleep(plan["after"])
                fail_reads(directory, plan["reads"], plan["reads_for"])
                (directory / STRUCK).touch()
            case action:
                raise ValueError(action)

    return probe


def _strike_and_kill(directory: Path) -> None:
    (directory / STRUCK).touch()
    kill_this_process()


async def watch_parent() -> None:
    """A worker must not outlive the harness that started it."""
    parent = os.getppid()
    while os.getppid() == parent:
        await asyncio.sleep(1)
    kill_this_process()
