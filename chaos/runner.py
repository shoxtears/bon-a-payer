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
from chaos.judge import BAD
from chaos.lane import ROOT, STUCK_AFTER, Discarded, Job, Lane, TemporalLost, temporal_alive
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
# Everything a run executes: any change to it makes another code, and earlier results are not
# reused. The report is made after the runs.
SOURCES = ("src/bap", "services", "chaos")
NOT_A_SOURCE = ("chaos/report.py",)
Line = dict[str, object]
"""A line of the results file: ``kind`` is ``result``, ``started`` or ``discarded``."""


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
    code_changed: bool = False


def code_files() -> list[Path]:
    files = [ROOT / "uv.lock"]
    for source in SOURCES:
        files += [
            path
            for path in (ROOT / source).rglob("*")
            if path.is_file() and (path.suffix in (".py", ".sql") or path.parent.name == "prompts")
        ]
    return sorted(p for p in files if str(p.relative_to(ROOT)) not in NOT_A_SOURCE)


def fingerprint() -> str:
    """Of the code under test and of the harness."""
    digest = hashlib.sha256()
    for file in code_files():
        digest.update(str(file.relative_to(ROOT)).encode() + b"\0" + file.read_bytes() + b"\0")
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


def lines(results: Path, code: str) -> list[Line]:
    """Every line of this code, over all starts."""
    found: list[Line] = []
    if results.exists():
        for text in results.read_text().splitlines():
            with contextlib.suppress(json.JSONDecodeError):  # a line cut off by a stop
                line = json.loads(text)
                if line["code"] == code:
                    found.append({"kind": "result"} | line)
    return found


def key_of(line: Line) -> str:
    return f"{line['system']}|{line['cell']}|{line['rep']}"


def bad(line: Line) -> bool:
    return (
        line["outcome"] in BAD
        or line["rival"] in BAD
        or bool(line["breaches"])
        or bool(line["stuck"])
    )


def latest(found: Sequence[Line]) -> dict[str, Line]:
    """The result that counts for each job: the first bad one, struck or not, as it stands.
    Else the last one whose fault struck, else the last.
    """
    chosen: dict[str, Line] = {}
    for line in found:
        if line["kind"] == "result":
            key = key_of(line)
            kept = chosen.get(key)
            if kept is None or (
                not bad(kept) and (bad(line) or line["struck"] or not kept["struck"])
            ):
                chosen[key] = line
    return chosen


def finished(results: Path, code: str) -> dict[str, Line]:
    return latest(lines(results, code))


def remaining(wanted: Sequence[Job], results: Path, code: str) -> list[Job]:
    """A clean run whose fault did not strike says nothing about its cell and is made again."""
    done = finished(results, code)
    return [
        job
        for job in wanted
        if job.key not in done or not (done[job.key]["struck"] or bad(done[job.key]))
    ]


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


async def run(
    todo: Sequence[Job], lanes: int, results: Path, code: str, commit: str = ""
) -> Measured:
    """Append to ``results`` a line when a run starts and one for how it ended.

    ``code`` is the fingerprint at the start. No result is written once the code differs.
    """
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

    def unchanged() -> bool:
        if not measured.code_changed and fingerprint() != code:
            measured.code_changed = True
            logging.error(
                "the code is not what it was when the run started (%s): nothing more is written "
                "as a result. Run from a clone of one commit that nothing edits.",
                code,
            )
        return not measured.code_changed

    def write(kind: str, job: Job, body: Line) -> None:
        head = {"kind": kind, "system": job.system, "cell": job.cell.id, "rep": job.rep}
        line = head | body | {"code": code, "commit": commit}
        with results.open("a") as out:
            out.write(json.dumps(line) + "\n")

    def discard(job: Job, reason: str, error: bool, facts: dict[str, object]) -> None:
        kept = {
            "journal": facts.get("journal", []),
            "rows": facts.get("books", []),
            "commits": facts.get("commits"),
        }
        write("discarded", job, {"job": job.key, "reason": reason, "error": error} | kept)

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
                if queue.empty() or not unchanged():
                    return
                job = queue.get_nowait()
                write("started", job, {})
                try:
                    # The lane gives up sooner; this only guards against the lane itself.
                    async with asyncio.timeout(STUCK_AFTER + 200):
                        record = await ours.run(job)
                except Exception as error:
                    await ours.reset()
                    lost = (
                        isinstance(error, TemporalLost)
                        or isinstance(error.__cause__, TemporalLost)
                        or not await temporal_alive(client)
                    )
                    facts = error.facts if isinstance(error, Discarded) else {}
                    again = lost and repeats[job.key] < REPEATS
                    discard(job, str(error) or repr(error), not again, facts)
                    if again:
                        logging.warning("no answer from Temporal; %s is run again", job.key)
                        repeats[job.key] += 1
                        measured.repeated += 1
                        queue.put_nowait(job)
                    else:
                        measured.errors += 1
                        logging.exception("the harness failed on %s", job.key)
                    continue
                if not unchanged():
                    discard(job, "the code changed during the run", True, record.facts)
                    return
                write("result", job, asdict(record))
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
