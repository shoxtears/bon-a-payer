"""Run the jobs of the matrix on several lanes and append each result to a file."""

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from bap.workflow.worker import connect
from chaos.lane import ROOT, STUCK_AFTER, Job, Lane, TemporalLost, temporal_alive
from chaos.matrix import SYSTEMS, Group, cells, not_applicable
from chaos.settings import TEMPORAL

# A loaded machine stretches the deadlines of the protocol: above this load only a few lanes
# take new work.
MAX_LOAD = 12.0
LANES_ALWAYS = 3
# A Temporal that is gone this long will not come back by itself: stop, and be resumed.
GIVE_UP_AFTER = 300.0
# A run that loses Temporal this often is not the victim of an outage.
REPEATS = 3
SOURCES = ("chaos", "src/bap/workflow", "src/bap/db", "services/erp")
# Changing these does not change what a run does.
NOT_A_SOURCE = ("chaos/report.py", "chaos/runner.py", "chaos/__main__.py")


@dataclass
class Measured:
    seconds: float = 0.0
    temporal_peak_mib: float = 0.0
    errors: int = 0
    repeated: int = 0
    """Runs thrown away because Temporal did not answer, and run again."""
    gave_up: bool = False
    temporal_start_mib: float = 0.0
    temporal_end_mib: float = 0.0


def fingerprint() -> str:
    """Of the code under test and of the harness: a result of other code is not reused."""
    digest = hashlib.sha256()
    files = [ROOT / "src/bap/erp_client.py", ROOT / "src/bap/contracts.py"]
    for source in SOURCES:
        files += [p for p in (ROOT / source).rglob("*") if p.suffix in (".py", ".sql")]
    for file in sorted(files):
        if str(file.relative_to(ROOT)) not in NOT_A_SOURCE:
            digest.update(str(file.relative_to(ROOT)).encode() + file.read_bytes())
    return digest.hexdigest()[:16]


def jobs(
    reps: dict[Group, int], patterns: Sequence[str] = (), systems: Sequence[str] = SYSTEMS
) -> list[Job]:
    """Every applicable cell of each system, as often as its group is repeated."""
    chosen: list[Job] = []
    index = 0
    for system in SYSTEMS:
        for cell in cells():
            for rep in range(reps[cell.group]):
                index += 1
                if (
                    system in systems
                    and not_applicable(system, cell) is None
                    and (not patterns or any(fnmatchcase(cell.id, p) for p in patterns))
                ):
                    chosen.append(Job(system, cell, rep, index))
    return chosen


def finished(results: Path, code: str) -> dict[str, dict[str, object]]:
    """The results of this code that are already in the file."""
    done: dict[str, dict[str, object]] = {}
    if results.exists():
        for line in results.read_text().splitlines():
            with contextlib.suppress(json.JSONDecodeError):  # a line cut off by a stop
                record = json.loads(line)
                if record["code"] == code:
                    done[f"{record['system']}|{record['cell']}|{record['rep']}"] = record
    return done


async def temporal_mib() -> float:
    process = await asyncio.create_subprocess_exec(
        "docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", "bap-temporal",
        stdout=asyncio.subprocess.PIPE,
    )  # fmt: skip
    out, _ = await process.communicate()
    used = out.decode().split("/")[0].strip()
    if not used or used == "0B":  # the container is not running
        return 0.0
    if used.endswith("GiB"):
        return float(used[:-3]) * 1024
    return float(used[:-3]) if used.endswith("MiB") else 0.0


async def run(todo: Sequence[Job], lanes: int, results: Path, code: str) -> Measured:
    """Append one line per finished run to ``results``. A run the harness failed is not written."""
    measured = Measured()
    results.parent.mkdir(parents=True, exist_ok=True)
    # Jobs of one system together, so that a lane keeps its worker; mixed within a system, so
    # that slow and quick runs spread over the lanes.
    order = sorted(
        todo,
        key=lambda j: (SYSTEMS.index(j.system), hashlib.sha256(j.key.encode()).digest()),
    )
    queue: asyncio.Queue[Job] = asyncio.Queue()
    for job in order:
        queue.put_nowait(job)
    client = await connect(TEMPORAL, identity="bap-chaos")
    directory = Path(tempfile.mkdtemp(prefix="bap-chaos-"))
    started = time.monotonic()
    done = 0
    repeats: Counter[str] = Counter()
    measured.temporal_start_mib = await temporal_mib()

    async def temporal_back() -> bool:
        """Wait for Temporal before a run. False if it stayed away too long."""
        if measured.gave_up:
            return False
        since = time.monotonic()
        while not await temporal_alive(client):
            if time.monotonic() - since > GIVE_UP_AFTER:
                logging.error("Temporal is gone; stopping. The same command resumes the run.")
                measured.gave_up = True
                return False
            await asyncio.sleep(2)
        return True

    async def lane(number: int) -> None:
        nonlocal done
        # By code, so that a new run does not overwrite what an earlier one left.
        evidence = results.parent / f"evidence-{code}"
        async with Lane(directory / str(number), client, evidence).running() as ours:
            while not queue.empty():
                if number >= LANES_ALWAYS and os.getloadavg()[0] > MAX_LOAD:
                    await asyncio.sleep(15)
                    continue
                if not await temporal_back():
                    return
                if queue.empty():
                    return
                job = queue.get_nowait()
                try:
                    async with asyncio.timeout(STUCK_AFTER + 90):
                        record = await ours.run(job)
                except Exception as error:
                    await ours.reset()
                    lost = isinstance(error, TemporalLost) or not await temporal_alive(client)
                    if lost and repeats[job.key] < REPEATS:
                        logging.warning(
                            "no answer from Temporal (%s); %s is run again", repr(error), job.key
                        )
                        repeats[job.key] += 1
                        measured.repeated += 1
                        queue.put_nowait(job)
                    else:
                        measured.errors += 1
                        logging.exception("the harness failed on %s", job.key)
                    continue
                line = json.dumps(asdict(record) | {"code": code})
                with results.open("a") as out:
                    out.write(line + "\n")
                done += 1
                if done % 50 == 0:
                    elapsed = time.monotonic() - started
                    logging.info("%d of %d runs, %.0f s, load %.1f", done, len(order), elapsed,
                                 os.getloadavg()[0])  # fmt: skip

    async def watch() -> None:
        while True:
            used = await temporal_mib()
            measured.temporal_peak_mib = max(measured.temporal_peak_mib, used)
            await asyncio.sleep(20)

    watcher = asyncio.create_task(watch())
    try:
        async with asyncio.TaskGroup() as group:
            for number in range(min(lanes, len(order))):
                group.create_task(lane(number))
    finally:
        watcher.cancel()
        measured.temporal_end_mib = await temporal_mib()
        measured.seconds = time.monotonic() - started
        if not measured.errors and not measured.gave_up:
            shutil.rmtree(directory, ignore_errors=True)
        else:
            logging.warning("the logs of the lanes are in %s", directory)
    return measured
