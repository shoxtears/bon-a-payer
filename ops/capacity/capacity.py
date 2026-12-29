"""``make capacity``: what this machine does with 100 dev invoices, 1, 4 and 8 at a time.

The API, the ERP, the gateway and the worker are real processes. The gateway replays, so model
time is not in any number. Every finished run is one line under ``var/capacity``; the same
command goes on after a stop. Needs ``make up``.
"""

import argparse
import asyncio
import contextlib
import gzip
import json
import logging
import os
import platform
import random
import socket
import statistics
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import anthropic
import httpx
from psycopg import AsyncConnection
from temporalio import activity
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client
from temporalio.service import RPCError

from bap.db.store import Database
from bap.erp_client import world_to_erp
from bap.eval import data
from bap.extract.router import Router
from bap.read.container import open_file
from bap.workflow import worker
from chaos.__main__ import heavy_lock, stop_on_signals
from chaos.lane import database_schema
from chaos.settings import TEMPORAL
from services.api import views
from services.gateway.recordings import JSON_OBJECT, Recordings

ROOT = Path(__file__).parents[2]
FOLDER = ROOT / "var/capacity"
CALIBRATION = ROOT / "fixtures/demo/calibration.json"
SEED = 20261229
INVOICES = 100
PARALLEL = (1, 4, 8)
REPEATS = 3
API_PORT, ERP_PORT, GATEWAY_PORT = 8200, 8201, 8202
COMMIT_DELAY = "15"
SETTLE_WITHIN = 600.0
ACTOR = "capacity"
CONTAINERS = ("bap-postgres", "bap-temporal")
MODEL_RUNS = ("dev500-llm-text", "dev500-llm-vision")
# From this busy share on, the PDF lock is said to limit the throughput.
LOCK_IS_THE_LIMIT = 0.9
NOTE = (
    "Model time is not in these numbers: the gateway replays recorded answers. The worker holds "
    "its PDF lock during the model call, so with live calls one worker reads one page file at a "
    "time, whatever the number of uploads in parallel. The replayed answers are from the "
    "dev-final runs, which were sent in batches and hold no times; the model times beside them "
    "are from the live calls of the dev500 runs. The invoices are not a random sample of dev: "
    "they are the first whose order numbers and supplier names collide with no earlier one, so "
    "that one ERP holds all their books."
)


# --- arithmetic -----------------------------------------------------------------------------------


def percentile(values: Sequence[float], q: int) -> float:
    """The q-th percentile, linear between the two nearest ranks."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def recommend(per_minute: Mapping[int, float]) -> int:
    """8 has to bring at least 15% more than 4."""
    return 8 if per_minute[8] >= 1.15 * per_minute[4] else 4


def schedule(seed: int, parallel: Sequence[int], repeats: int) -> list[tuple[int, int]]:
    runs = [(p, r) for p in parallel for r in range(repeats)]
    random.Random(seed).shuffle(runs)  # noqa: S311
    return runs


def finished(results: Path, commit: str, invoices: int) -> dict[tuple[int, int], dict[str, object]]:
    """The runs that need not be done again. A line cut off by a stop is left out."""
    found: dict[tuple[int, int], dict[str, object]] = {}
    if not results.exists():
        return found
    for line in results.read_text().splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row["commit"] == commit and row["invoices"] == invoices:
            found[row["parallel"], row["repeat"]] = row
    return found


def model_time(runs: Path = ROOT / "runs") -> dict[str, object]:
    """Seconds per model call, from recorded runs whose calls were live."""
    out: dict[str, object] = {}
    for name in MODEL_RUNS:
        path = runs / f"{name}-claude-haiku-5-5.jsonl.gz"
        with gzip.open(path, "rt") as lines:
            rows = [json.loads(line) for line in lines]
        times = [float(r["latency_s"]) for r in rows if r["latency_s"] is not None]
        out[path.name] = {
            "calls": len(times),
            "p50_s": round(percentile(times, 50), 2),
            "p95_s": round(percentile(times, 95), 2),
            "mean_s": round(statistics.fmean(times), 2),
        }
    return out


# --- what the runs share --------------------------------------------------------------------------


def _recorded_answers() -> dict[str, dict[str, object]]:
    """By history id, the answers of the frozen arm on dev, as the committed runs hold them."""
    found: dict[str, dict[str, object]] = {}
    for name in ("llm-text", "llm-vision"):
        with gzip.open(ROOT / f"runs/dev-final-{name}-claude-haiku-5-5.jsonl.gz", "rt") as lines:
            for line in lines:
                row = json.loads(line)
                if row["status"] == "ok":
                    found[row["history_id"]] = row
    return found


def prepare(folder: Path, invoices: int) -> None:
    """The first dev invoices whose books do not collide, their files and the gateway's answers."""
    done = folder / f"prepared-{invoices}.json"
    if done.exists():
        return
    (folder / "invoices").mkdir(parents=True, exist_ok=True)
    client = anthropic.Anthropic(api_key="unused")  # only builds requests
    router = Router(client)
    recordings = Recordings(folder / "recordings")
    answers = _recorded_answers()
    orders: set[str] = set()
    names: set[str] = set()
    chosen: list[dict[str, str]] = []
    worlds: list[object] = []
    os.chdir(ROOT)  # the data set names its files from here
    for item in data.dataset("dev"):
        if len(chosen) == invoices:
            break
        history, content = item.history, item.content
        world = history.records
        world_orders = {o.number for o in world.orders}
        world_names = {s.company.name.casefold() for s in world.suppliers}
        if world_orders & orders or world_names & names:
            continue
        paged = open_file(content).media_type == "application/pdf"
        if paged:
            row = answers.get(history.history_id)
            if row is None or row["sha256"] != item.sha256:
                continue
            params = router.arm_for(content).request(content)
            sent = JSON_OBJECT.validate_python(dict(params))
            recordings.save(sent, 0, JSON_OBJECT.validate_python(_message(row)))
        orders |= world_orders
        names |= world_names
        name = f"{history.history_id}.{'pdf' if paged else 'xml'}"
        (folder / "invoices" / name).write_bytes(content)
        chosen.append({"file": name, "received_on": history.received_on.isoformat()})
        worlds.append(world_to_erp(world))
    assert len(chosen) == invoices, "dev has not enough invoices whose books are apart"
    done.write_text(json.dumps({"invoices": chosen, "worlds": worlds}, default=str))


def _message(row: Mapping[str, object]) -> dict[str, object]:
    return {
        "id": f"msg_{row['history_id']}",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": row["raw"]}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"]},
    }


def resent(content: bytes, mark: str) -> bytes:
    """Other bytes, same invoice: a run never meets the workflows of an earlier run."""
    if content.startswith(b"%PDF"):
        body, found, end = content.rpartition(b"startxref")
        assert found
        return body + f"% {mark}\n".encode() + found + end
    return content + f"\n<!-- {mark} -->".encode()


# --- processes and memory -------------------------------------------------------------------------


def process_table() -> list[tuple[int, int, int, str]]:
    """Pid, parent, resident KiB and state of every process."""
    command = ["/bin/ps", "-axo", "pid=,ppid=,rss=,stat="]
    out = subprocess.run(command, capture_output=True, text=True, check=True).stdout  # noqa: S603
    rows = (line.split() for line in out.splitlines())
    return [(int(p), int(pp), int(rss), stat) for p, pp, rss, stat in rows]


def tree(table: Sequence[tuple[int, int, int, str]], root: int) -> list[int]:
    """``root`` and its descendants."""
    found = [root]
    for pid in found:
        found += [p for p, parent, _, _ in table if parent == pid]
    return found


def _mib(text: str) -> float:
    """``123.4MiB`` or ``1.2GiB`` of ``docker stats``."""
    for unit, factor in (("GiB", 1024.0), ("MiB", 1.0), ("KiB", 1 / 1024), ("B", 1 / 1024**2)):
        if text.endswith(unit):
            return float(text.removesuffix(unit)) * factor
    raise ValueError(text)


class Memory:
    """Peak resident memory per service, sampled in a thread. A service counts its children."""

    def __init__(self, services: Mapping[str, int]) -> None:
        self.services = services
        self.peak: dict[str, float] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def _keep(self, name: str, mib: float) -> None:
        self.peak[name] = max(self.peak.get(name, 0.0), round(mib, 1))

    def _sample(self) -> None:
        turn = 0
        while not self._stop.is_set():
            table = process_table()
            rss = {pid: kib for pid, _, kib, _ in table}
            for name, root in self.services.items():
                self._keep(name, sum(rss.get(p, 0) for p in tree(table, root)) / 1024)
            if turn % 10 == 0:
                self._containers()
            turn += 1
            self._stop.wait(0.5)

    def _containers(self) -> None:
        form = "{{.Name}} {{.MemUsage}}"
        command = ["docker", "stats", "--no-stream", "--format", form, *CONTAINERS]
        out = subprocess.run(command, capture_output=True, text=True)  # noqa: S603
        for line in out.stdout.splitlines():
            name, used = line.split()[:2]
            self._keep(name, _mib(used))

    @contextlib.contextmanager
    def sampling(self) -> Generator[None]:
        self._thread.start()
        try:
            yield
        finally:
            self._stop.set()
            self._thread.join()


def _environment(extra: Mapping[str, str]) -> dict[str, str]:
    """Without the settings of the developer's shell, and without any model key."""
    kept = {k: v for k, v in os.environ.items() if not k.startswith(("BAP_", "ANTHROPIC", "OTEL_"))}
    return kept | {"PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}"} | dict(extra)


@contextlib.contextmanager
def service(
    directory: Path, name: str, module: Sequence[str], env: Mapping[str, str]
) -> Generator[subprocess.Popen[bytes]]:
    with (directory / f"{name}.log").open("ab") as out:
        process = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", *module],
            cwd=ROOT,
            env=_environment(env),
            stdout=out,
            stderr=out,
        )
    try:
        yield process
    finally:
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


async def _until(ready: Callable[[], bool], process: subprocess.Popen[bytes], log: Path) -> None:
    async with asyncio.timeout(90):
        while not ready():
            if process.poll() is not None:
                raise RuntimeError(log.read_text()[-2000:])
            await asyncio.sleep(0.1)


def _answers(url: str) -> Callable[[], bool]:
    def ready() -> bool:
        with contextlib.suppress(httpx.TransportError):
            return httpx.get(url, trust_env=False, timeout=5).is_success
        return False

    return ready


def _free(port: int) -> None:
    with socket.socket() as taken:
        if taken.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"port {port} is in use: stop what listens there")


# --- the worker process ---------------------------------------------------------------------------


class TimedSteps(worker.WorkerSteps):
    """Writes how long each step waited for the PDF lock and how long it held it."""

    async def _reading[**P, T](self, run: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        step = activity.info().activity_type
        asked = time.monotonic()

        def timed(*a: P.args, **k: P.kwargs) -> T:
            started = time.monotonic()
            try:
                return run(*a, **k)
            finally:
                line = {
                    "step": step,
                    "waited": started - asked,
                    "held": time.monotonic() - started,
                }
                with open(os.environ["BAP_CAPACITY_LOCKLOG"], "a") as out:
                    out.write(json.dumps(line) + "\n")

        return await super()._reading(timed, *args, **kwargs)


def run_worker() -> None:
    """The product's worker with ``TimedSteps`` in the place of its steps."""
    serve = worker.serve

    async def announced(made: object) -> None:
        Path(os.environ["BAP_CAPACITY_READY"]).touch()
        await serve(made)  # pyright: ignore[reportArgumentType]

    worker.WorkerSteps = TimedSteps
    worker.serve = announced
    asyncio.run(worker.run(os.environ))
    os._exit(0)


# --- one run --------------------------------------------------------------------------------------


async def _send_all(
    api: str, dsn: str, files: Sequence[tuple[str, bytes, str]], parallel: int
) -> tuple[list[float], list[str], float]:
    """Seconds from upload to the end or the question, the ids, and the wall time."""
    waiting: dict[str, asyncio.Event] = {}
    settled: set[str] = set()

    async def watch() -> None:
        query = "SELECT DISTINCT workflow_id FROM events WHERE action IN ('asked', 'finished')"
        async with await AsyncConnection.connect(dsn, autocommit=True) as connection:
            while True:
                for (found,) in await (await connection.execute(query)).fetchall():
                    settled.add(found)
                    if found in waiting:
                        waiting[found].set()
                await asyncio.sleep(0.05)

    todo = list(reversed(files))
    seconds: list[float] = []
    ids: list[str] = []

    async def upload(http: httpx.AsyncClient) -> None:
        while todo:
            name, content, received_on = todo.pop()
            started = time.monotonic()
            answer = await http.post(
                "/api/invoices",
                files={"file": (name, content)},
                data={"received_on": received_on},
                headers={"X-User": ACTOR},
            )
            answer.raise_for_status()
            document = str(answer.json()["id"])
            ids.append(document)
            waiting[document] = asyncio.Event()
            if document not in settled:
                async with asyncio.timeout(SETTLE_WITHIN):
                    await waiting[document].wait()
            seconds.append(time.monotonic() - started)

    watcher = asyncio.create_task(watch())
    try:
        started = time.monotonic()
        async with (
            httpx.AsyncClient(base_url=api, trust_env=False, timeout=60) as http,
            asyncio.TaskGroup() as group,
        ):
            for _ in range(parallel):
                group.create_task(upload(http))
        return seconds, ids, time.monotonic() - started
    finally:
        watcher.cancel()


def add_activities(events: Iterable[HistoryEvent], found: dict[str, dict[str, float]]) -> None:
    """Add the completed activities of one workflow's history to ``found``, by type.

    A history holds the start of the last attempt only, so the time from scheduling to it holds
    the earlier attempts too. An activity that was retried is left out of the waiting time.
    """
    scheduled: dict[int, tuple[str, float]] = {}
    started: dict[int, tuple[float, int]] = {}
    for event in events:
        at = event.event_time.ToNanoseconds() / 1e9
        if event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED:
            kind = event.activity_task_scheduled_event_attributes.activity_type.name
            scheduled[event.event_id] = (kind, at)
        elif event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_STARTED:
            start = event.activity_task_started_event_attributes
            started[start.scheduled_event_id] = (at, start.attempt)
        elif event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_COMPLETED:
            of = event.activity_task_completed_event_attributes.scheduled_event_id
            kind, since = scheduled[of]
            began, attempt = started[of]
            row = found.setdefault(
                kind,
                dict.fromkeys(("count", "attempts", "retried", "run_s", "wait_s", "max_wait_s"), 0),
            )
            row["count"] += 1
            row["attempts"] += attempt
            row["run_s"] += at - began
            if attempt > 1:
                row["retried"] += 1
            else:
                row["wait_s"] += began - since
                row["max_wait_s"] = max(row["max_wait_s"], began - since)


async def _activities(client: Client, ids: Sequence[str]) -> dict[str, dict[str, float]]:
    """By activity type, from Temporal's histories: attempts, waiting and run time."""
    found: dict[str, dict[str, float]] = {}
    for workflow_id in ids:
        history = await client.get_workflow_handle(workflow_id).fetch_history()
        add_activities(history.events, found)
    return {k: {n: round(v, 3) for n, v in row.items()} for k, row in found.items()}


def _lock_use(log: Path) -> dict[str, dict[str, float]]:
    found: dict[str, dict[str, float]] = {}
    for line in log.read_text().splitlines():
        entry = json.loads(line)
        row = found.setdefault(entry["step"], {"held_s": 0.0, "waited_s": 0.0, "max_waited_s": 0.0})
        row["held_s"] += entry["held"]
        row["waited_s"] += entry["waited"]
        row["max_waited_s"] = max(row["max_waited_s"], entry["waited"])
    return {k: {n: round(v, 3) for n, v in row.items()} for k, row in found.items()}


async def measure(folder: Path, invoices: int, parallel: int, repeat: int) -> dict[str, object]:
    prepared = json.loads((folder / f"prepared-{invoices}.json").read_text())
    mark = f"capacity {uuid.uuid4().hex[:12]}"
    directory = folder / "runs" / f"{parallel}-{repeat}-{mark[-12:]}"
    directory.mkdir(parents=True)
    files = [
        (i["file"], resent((folder / "invoices" / i["file"]).read_bytes(), mark), i["received_on"])
        for i in prepared["invoices"]
    ]
    for port in (API_PORT, ERP_PORT, GATEWAY_PORT):
        _free(port)
    api, erp, gateway = (f"http://127.0.0.1:{p}" for p in (API_PORT, ERP_PORT, GATEWAY_PORT))
    start = {"at": datetime.now(UTC).isoformat(), "load": os.getloadavg(), "power": power()}
    client = await worker.connect(TEMPORAL)
    async with database_schema(f"capacity_{mark[-12:]}") as dsn:
        shared = {
            "BAP_DATABASE_URL": dsn,
            "BAP_TEMPORAL": TEMPORAL,
            "BAP_TASK_QUEUE": mark.replace(" ", "-"),
            "BAP_DOCUMENTS": str(directory / "documents"),
            "BAP_PAGE_CACHE": str(directory / "pages"),
            "BAP_CALIBRATION": str(CALIBRATION),
            "BAP_ERP_URL": erp,
            "BAP_ERP_COMMIT_DELAY": COMMIT_DELAY,
            "BAP_CAPACITY_LOCKLOG": str(directory / "lock.jsonl"),
            "BAP_CAPACITY_READY": str(directory / "ready"),
        }
        erp_env = shared | {"BAP_ERP_DB": str(directory / "erp.sqlite3"), "BAP_ERP_ADMIN": "1"}
        gateway_env = shared | {
            "BAP_GATEWAY_MODE": "replay",
            "BAP_RECORDINGS": str(folder / "recordings"),
            "BAP_LEDGER": str(directory / "spend.sqlite3"),
        }
        with (
            service(directory, "erp", ["services.erp"], erp_env) as erp_process,
            service(directory, "gateway", ["services.gateway"], gateway_env) as gateway_process,
            service(directory, "api", ["services.api"], shared) as api_process,
            service(directory, "worker", ["ops.capacity.capacity", "worker"], shared) as working,
        ):
            await _until(_answers(f"{erp}/healthz"), erp_process, directory / "erp.log")
            await _until(_answers(f"{gateway}/healthz"), gateway_process, directory / "gateway.log")
            await _until(_answers(f"{api}/api/healthz"), api_process, directory / "api.log")
            await _until((directory / "ready").exists, working, directory / "worker.log")
            async with httpx.AsyncClient(base_url=erp, trust_env=False, timeout=60) as books:
                for world in prepared["worlds"]:
                    (await books.post("/admin/load", json=world)).raise_for_status()
            database = Database(dsn)
            certification = worker.certification(CALIBRATION, worker.installed())
            certified = [c for c in certification.certificates if c.threshold is not None]
            assert certified, certification.reason
            await worker.set_dial(database, certified[0].stop.alpha, ACTOR)

            memory = Memory(
                {
                    "api": api_process.pid,
                    "erp": erp_process.pid,
                    "gateway": gateway_process.pid,
                    "worker": working.pid,
                }
            )
            ids: list[str] = []
            try:
                with memory.sampling():
                    seconds, ids, wall = await _send_all(api, dsn, files, parallel)
                activities = await _activities(client, ids)
                phases = Counter[str]()
                for document in ids:
                    row = await views.summary(dsn, "", document)
                    assert row is not None
                    phases[row.phase.value] += 1
                async with httpx.AsyncClient(base_url=erp, trust_env=False) as books:
                    audit = (await books.get("/admin/audit")).json()["EVENTS"]
            finally:
                # Invoices that wait for a person would wait in Temporal for good.
                for document in ids:
                    with contextlib.suppress(RPCError):  # it has finished
                        await client.get_workflow_handle(document).terminate("the run is over")
        unanswered = (directory / "gateway.log").read_text().count('" 404')
        assert not unanswered, f"{unanswered} model requests had no recording"
    calls = Counter(
        f"{e['method']} {'/'.join(str(e['path']).split('/')[:3])}"
        for e in audit
        if e["event"] == "request" and str(e["path"]).startswith("/api/")
    )
    lock = _lock_use(directory / "lock.jsonl")
    return {
        "parallel": parallel,
        "repeat": repeat,
        "invoices": invoices,
        "start": start,
        "wall_s": round(wall, 2),
        "per_minute": round(60 * len(seconds) / wall, 2),
        "p50_s": round(percentile(seconds, 50), 3),
        "p95_s": round(percentile(seconds, 95), 3),
        "max_s": round(max(seconds), 3),
        "ended_as": dict(sorted(phases.items())),
        "erp_calls": {"total": sum(calls.values()), **dict(sorted(calls.items()))},
        "peak_memory_mib": memory.peak,
        "oldest_waiting_activity_s": max(a["max_wait_s"] for a in activities.values()),
        "retried_activities": int(sum(a["retried"] for a in activities.values())),
        "activities": activities,
        "pdf_lock": lock,
        "pdf_lock_busy_share": round(sum(s["held_s"] for s in lock.values()) / wall, 3),
    }


# --- the report -----------------------------------------------------------------------------------


def _command(*command: str) -> str:
    return subprocess.run(command, capture_output=True, text=True).stdout.strip()  # noqa: S603


def power() -> str:
    return _command("pmset", "-g", "batt") if sys.platform == "darwin" else "not read"


def machine() -> dict[str, object]:
    cpu = memory = ""
    if sys.platform == "darwin":
        cpu = _command("sysctl", "-n", "machdep.cpu.brand_string")
        memory = f"{int(_command('sysctl', '-n', 'hw.memsize')) / 1024**3:.0f} GB"
    return {
        "cpu": cpu or platform.processor(),
        "cores": os.cpu_count(),
        "memory": memory,
        "system": platform.platform(),
    }


def summary(rows: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """Per level of parallelism the median of its runs, and the level to use."""
    levels: dict[int, dict[str, object]] = {}
    for parallel in sorted({int(str(r["parallel"])) for r in rows}):
        runs = [r for r in rows if r["parallel"] == parallel]
        row: dict[str, object] = {"runs": len(runs)}
        for name in ("per_minute", "p50_s", "p95_s", "pdf_lock_busy_share"):
            row[name] = round(statistics.median(float(str(r[name])) for r in runs), 3)
        row["oldest_waiting_activity_s"] = max(
            float(str(r["oldest_waiting_activity_s"])) for r in runs
        )
        held = defaultdict[str, float](float)
        peak: dict[str, float] = {}
        for run in runs:
            lock = JSON_OBJECT.validate_python(run["pdf_lock"])
            for step, use in lock.items():
                held[step] += float(str(JSON_OBJECT.validate_python(use)["held_s"]))
            for name, mib in JSON_OBJECT.validate_python(run["peak_memory_mib"]).items():
                peak[name] = max(peak.get(name, 0.0), float(str(mib)))
        row["pdf_lock_held_s_by_step"] = {
            step: round(seconds / len(runs), 1)
            for step, seconds in sorted(held.items(), key=lambda pair: -pair[1])
        }
        row["peak_memory_mib"] = peak
        levels[parallel] = row
    out: dict[str, object] = {"levels": levels}
    if {4, 8} <= levels.keys():
        rates = {p: float(str(row["per_minute"])) for p, row in levels.items()}
        out["gain_of_8_over_4"] = round(rates[8] / rates[4] - 1, 3)
        out["recommended_parallel"] = recommend(rates)
        most = JSON_OBJECT.validate_python(levels[4]["pdf_lock_held_s_by_step"])
        step = next(iter(most))
        share = float(str(levels[4]["pdf_lock_busy_share"]))
        out["longest_pdf_lock_step"] = step
        out["pdf_lock_busy_share_at_4"] = share
        if share >= LOCK_IS_THE_LIMIT:
            out["limit"] = (
                f"At 4 in parallel the PDF lock was held for {share:.0%} of the run and limits "
                f"the throughput; {step} held it longest."
            )
    return out


def kinds(folder: Path, invoices: int) -> dict[str, int]:
    """An invoice that is only XML is read without a model and without the PDF library."""
    prepared = json.loads((folder / f"prepared-{invoices}.json").read_text())
    return dict(Counter(Path(i["file"]).suffix[1:] for i in prepared["invoices"]))


def report(
    rows: Sequence[Mapping[str, object]], commit: str, invoices: int, files: Mapping[str, int]
) -> dict[str, object]:
    return {
        "machine": machine(),
        "note": NOTE,
        "seed": SEED,
        "commit": commit,
        "invoices_per_run": invoices,
        "files_per_run": dict(files),
        "model_time": model_time(),
        "summary": summary(rows),
        "runs": list(rows),
    }


def main() -> None:
    if sys.argv[1:] == ["worker"]:
        run_worker()
    parser = argparse.ArgumentParser(prog="python -m ops.capacity.capacity")
    parser.add_argument("--out", type=Path, default=ROOT / "reports/capacity.json")
    parser.add_argument("--results", type=Path, default=FOLDER / "runs.jsonl")
    parser.add_argument("--invoices", type=int, default=INVOICES, help="fewer for a trial")
    parser.add_argument("--repeats", type=int, default=REPEATS)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    stop_on_signals()

    commit = _command("git", "-C", str(ROOT), "rev-parse", "--short", "HEAD")
    prepare(FOLDER, args.invoices)
    wanted = schedule(SEED, PARALLEL, args.repeats)
    done = finished(args.results, commit, args.invoices)
    args.results.parent.mkdir(parents=True, exist_ok=True)
    logging.info("%d runs wanted, %d done; %s", len(wanted), len(done), power())
    for parallel, repeat in (run for run in wanted if run not in done):
        logging.info("waiting for the heavy lock")
        with heavy_lock():
            logging.info("run: %d in parallel, repeat %d", parallel, repeat)
            row = asyncio.run(measure(FOLDER, args.invoices, parallel, repeat))
        with args.results.open("a") as out:
            out.write(json.dumps(row | {"commit": commit}) + "\n")
        logging.info("%s per minute, p95 %s s", row["per_minute"], row["p95_s"])

    done = finished(args.results, commit, args.invoices)
    rows = [done[run] for run in wanted if run in done]
    files = kinds(FOLDER, args.invoices)
    args.out.write_text(json.dumps(report(rows, commit, args.invoices, files), indent=1) + "\n")
    print(json.dumps(summary(rows), indent=1))


if __name__ == "__main__":
    main()
