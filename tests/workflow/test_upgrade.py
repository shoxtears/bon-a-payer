"""Upgrade and roll back the worker while invoices wait (``make upgrade-demo``).

Version 1 is the installed code, version 2 a copy of it with ``ops/upgrade/v2.patch``. Both run
as their own processes against the real Temporal, Postgres and an ERP process.
"""

import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pytest
from psycopg import AsyncConnection
from reportlab.pdfgen.canvas import Canvas
from temporalio.api.enums.v1 import EventType, TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError
from workflow_harness import (
    TEMPORAL,
    Handle,
    System,
    checks,
    invoice_doc,
)

from bap.contracts import CheckStatus, FinalState, PostingState
from bap.workflow.models import InvoiceInput, LedgerEvidence, Phase
from bap.workflow.posting import business_key, reference_for, values_of
from bap.workflow.probes import Point
from bap.workflow.worker import SHUTDOWN_LIMIT, build_id
from bap.workflow.workflow import InvoiceWorkflow
from ops.upgrade import v2
from ops.upgrade.deployment import describe, open_invoices, set_current

ROOT = Path(__file__).parents[2]
# One name for every run: Temporal keeps deployments, and allows only so many of them.
QUEUE = "bap-upgrade-demo"
NOT_STARTED_FOR = timedelta(seconds=10)
GRACE = 30.0


@pytest.fixture(scope="module")
def version_2(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return v2.build(tmp_path_factory.mktemp("v2"))


def environment(tree: Path | None, **env: str) -> dict[str, str]:
    """``tree`` None is the installed code."""
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC")}
    inherited.pop("PYTHONPATH", None)
    if tree is not None:
        inherited["PYTHONPATH"] = str(tree)
    return inherited | env


def python(tree: Path | None, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, *args],
        cwd=ROOT,
        env=environment(tree),
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )


def build_id_of(tree: Path | None) -> str:
    found = python(tree, "-m", "ops.upgrade.deployment", "build-id")
    assert found.returncode == 0, found.stderr
    return found.stdout.strip()


def exit_code(process: subprocess.Popen[bytes]) -> int:
    """Waits as long as the grace period of a rollout, then kills."""
    try:
        return process.wait(timeout=GRACE)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.wait()


class Workers:
    """One process for each version that runs."""

    def __init__(self, system: System, directory: Path) -> None:
        self.system = system
        self.directory = directory
        self.gates = directory / "gates"
        self.gates.mkdir()
        self.running: dict[str, subprocess.Popen[bytes]] = {}

    async def start(self, name: str, tree: Path | None = None, *, versioned: bool = True) -> None:
        """Start and wait until it polls: a query or an update before that is refused."""
        # Compared with the server's own times: its clock can be far from ours.
        before = await self.last_poll(name)
        env = environment(
            tree,
            BAP_IDENTITY=name,
            BAP_TEMPORAL=TEMPORAL,
            BAP_WORKER_VERSIONING="1" if versioned else "",
        )
        command = [
            sys.executable,
            "-m",
            "ops.upgrade.worker",
            str(self.system.recorded),
            str(self.system.documents.directory),
            self.system.database.dsn,
            self.system.erp.url,
            self.system.task_queue,
            str(self.gates),
        ]
        with (self.directory / f"{name}.log").open("ab") as out:
            self.running[name] = subprocess.Popen(  # noqa: S603
                command, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT
            )
        async with asyncio.timeout(60):
            while await self.last_poll(name) <= before:
                assert self.running[name].poll() is None, name
                await asyncio.sleep(0.2)

    async def last_poll(self, name: str) -> int:
        """When the server last heard from a worker of this name, by its own clock."""
        request = DescribeTaskQueueRequest(
            namespace=self.system.client.namespace,
            task_queue=TaskQueue(name=self.system.task_queue),
            task_queue_type=TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW,
        )
        found = await self.system.client.workflow_service.describe_task_queue(request)
        times = (p.last_access_time.ToNanoseconds() for p in found.pollers if p.identity == name)
        return max(times, default=0)

    def stop(self, name: str) -> float:
        """SIGTERM, as a rollout does. Return the seconds it took."""
        process = self.running.pop(name)
        began = time.monotonic()
        process.terminate()
        assert exit_code(process) == 0, name
        return time.monotonic() - began

    def kill(self, name: str) -> None:
        process = self.running.pop(name)
        process.kill()
        process.wait()

    def resident_mib(self, name: str) -> int:
        command = ["ps", "-o", "rss=", "-p", str(self.running[name].pid)]
        return int(subprocess.check_output(command)) // 1024  # noqa: S603

    def close(self) -> None:
        for gate in self.gates.glob("hold-*"):
            gate.unlink()
        for name in list(self.running):
            process = self.running.pop(name)
            process.terminate()
            exit_code(process)


@pytest.fixture
async def workers(system: System, tmp_path: Path) -> AsyncIterator[Workers]:
    found = Workers(system, tmp_path)
    try:
        yield found
    finally:
        # Before the workers stop, so that no workflow is left open.
        await system.terminate_unfinished()
        found.close()
        for log in tmp_path.glob("*.log"):
            print(f"--- {log.name}\n{log.read_text()[-3000:]}")


@dataclass
class Invoice:
    name: str
    handle: Handle
    reference: str

    @property
    def number(self) -> str:
        return f"FA-{self.name}"


async def deliver(
    system: System,
    name: str,
    *,
    ask: bool = False,
    lose: bool = False,
    start_delay: timedelta | None = None,
) -> Invoice:
    """``ask``: a check fails, so a person is asked. ``lose``: the ERP never gets the first send."""
    doc = invoice_doc(f"FA-{name}")
    reference = reference_for(business_key(values_of(doc, "F001")))
    results = checks(price=CheckStatus.FAILED) if ask else checks()
    invoice = system.invoice(doc=doc, results=results, content=name.encode())
    if lose:
        system.erp.fault(reference, "lost_request")
    handle = await system.client.start_workflow(
        InvoiceWorkflow.run,
        invoice,
        id=f"upgrade-{name}-{uuid.uuid4().hex}",
        task_queue=system.task_queue,
        start_delay=start_delay,
    )
    system.started.append(handle)
    return Invoice(name, handle, reference)


async def held(system: System, workers: Workers, name: str, point: str = "") -> Invoice:
    """An invoice that stops at ``point``; by default after the ERP answered and before we
    recorded it.
    """
    doc = invoice_doc(f"FA-{name}")
    invoice = system.invoice(doc=doc, content=name.encode())
    workflow_id = f"upgrade-{name}-{uuid.uuid4().hex}"
    (workers.gates / f"hold-{workflow_id}").write_text(point)
    handle = await system.start(invoice, workflow_id)
    await until(lambda: (workers.gates / f"held-{workflow_id}").exists())
    return Invoice(name, handle, reference_for(business_key(values_of(doc, "F001"))))


def release(workers: Workers, invoice: Invoice) -> None:
    (workers.gates / f"hold-{invoice.handle.id}").unlink()


async def until(found: Callable[[], bool]) -> None:
    async with asyncio.timeout(90):
        while not found():
            await asyncio.sleep(0.05)


async def ledger_answer(system: System, invoice: Invoice, day: date) -> None:
    evidence = LedgerEvidence(attempt=1, name="Claire", day=day, reason="read the ledger")
    await invoice.handle.execute_update(InvoiceWorkflow.resolve, evidence)


async def ran_on(invoice: Invoice) -> set[str]:
    """The workers that ran a step of the invoice: its workflow code or an activity."""
    started = (
        EventType.EVENT_TYPE_ACTIVITY_TASK_STARTED,
        EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED,
    )
    found: set[str] = set()
    async for event in invoice.handle.fetch_history_events():
        if event.event_type == started[0]:
            found.add(event.activity_task_started_event_attributes.identity)
        elif event.event_type == started[1]:
            found.add(event.workflow_task_completed_event_attributes.identity)
    return found


async def outcome_column(system: System) -> dict[str, str]:
    async with await AsyncConnection.connect(system.database.dsn) as connection:
        cursor = await connection.execute("SELECT document, decided_outcome FROM invoices")
        return {document: outcome for document, outcome in await cursor.fetchall()}


async def can_replay(tree: Path | None, invoice: Invoice, directory: Path) -> str:
    """Empty if the code of ``tree`` can continue this invoice, else why not."""
    file = directory / f"{invoice.name}.json"
    history = await invoice.handle.fetch_history()
    file.write_text(history.to_json())
    found = python(tree, "-m", "ops.upgrade.replay", str(file))
    assert found.returncode in (0, 1), found.stderr
    return found.stdout


async def report(invoice: Invoice, system: System, versions: dict[str, str]) -> str:
    result = await invoice.handle.result()
    described = await invoice.handle.describe()
    entries = system.erp.ledger(invoice.reference)
    assert result.state is FinalState.POSTED, (invoice.name, result)
    assert [e["NO_ECR"] for e in entries] == [result.erp_entry_id], (invoice.name, entries)
    assert entries[0]["NO_FACT"] == invoice.number
    ran = await ran_on(invoice)
    assert len(ran) == 1, (invoice.name, ran)
    [name] = ran
    events = await system.database.events(invoice.handle.id)
    # The audit trail names the build that decided, and it is the one that recorded it.
    [decided] = [e for e in events if e.action == "decided"]
    assert decided.data["release"] == versions[name], invoice.name
    assert described.close_time is not None
    return (
        f"{invoice.name}  {name}  {described.start_time:%H:%M:%S}  "
        f"{described.close_time:%H:%M:%S}  {result.state}  entry {result.erp_entry_id}"
    )


async def test_two_versions_of_the_code_are_two_builds(version_2: Path) -> None:
    assert build_id_of(None) == build_id()
    assert build_id_of(version_2) != build_id()


@pytest.mark.services
async def test_version_1_works_on_the_schema_of_version_2(version_2: Path) -> None:
    env = environment(None, BAP_MIGRATIONS=str(version_2 / "bap" / "db" / "migrations"))
    command = [sys.executable, "-m", "pytest", "-p", "no:xdist", "-p", "ops.upgrade.new_schema"]
    command += ["-m", "services", "tests/workflow/test_state_machine.py"]
    command += ["tests/workflow/test_worker.py"]
    found = subprocess.run(  # noqa: S603
        command, cwd=ROOT, env=env, capture_output=True, text=True, check=False, timeout=600
    )

    assert found.returncode == 0, found.stdout[-4000:] + found.stderr[-2000:]


@pytest.mark.services
async def test_upgrade_and_roll_back_with_invoices_in_flight(
    system: System, workers: Workers, version_2: Path, tmp_path: Path
) -> None:
    system.task_queue = QUEUE
    one, two = build_id(), build_id_of(version_2)
    versions = {"v1": one, "v2": two}
    client = system.client
    log: list[str] = []

    async def make_current(name: str, what: str) -> None:
        await set_current(client, QUEUE, versions[name])
        info = await describe(client, QUEUE)
        assert info.routing_config.current_deployment_version.build_id == versions[name]
        log.append(f"{what}: current is {name}")

    await workers.start("v1")
    await make_current("v1", "start")
    memory: dict[str, int] = {}

    # --- version 1: four invoices in flight ------------------------------------------------
    asked = await deliver(system, "A-asked", ask=True)
    await system.until(asked.handle, Phase.AWAITING_REVIEW)
    lost = await deliver(system, "B-lost", lose=True)
    await system.until(lost.handle, Phase.UNRESOLVED)
    sending = await held(system, workers, "C-dispatched")
    memory["v1"] = workers.resident_mib("v1")

    # --- deploy version 2 -------------------------------------------------------------------
    migrated = python(
        version_2,
        "-c",
        "import asyncio, sys; from bap.db.migrate import migrate;"
        " print(asyncio.run(migrate(sys.argv[1])))",
        system.database.dsn,
    )
    assert "005_decided_outcome.sql" in migrated.stdout, migrated.stderr
    await workers.start("v2", version_2)  # it gets nothing until it is current
    later = await deliver(system, "D-not-started", start_delay=NOT_STARTED_FOR)
    await make_current("v2", "deploy")
    assert await ran_on(later) == set()

    # Version 2 could not continue an invoice of version 1: this is why they are pinned.
    why = await can_replay(version_2, asked, tmp_path)
    assert "Nondeterminism" in why
    assert await can_replay(None, asked, tmp_path) == ""

    release(workers, sending)  # its activity and the rest of it run on version 1
    await sending.handle.result()
    automatic = await deliver(system, "E-new")
    await automatic.handle.result()
    asked_2 = await deliver(system, "F-asked", ask=True)
    await system.until(asked_2.handle, Phase.AWAITING_REVIEW)
    lost_2 = await deliver(system, "G-lost", lose=True)
    await system.until(lost_2.handle, Phase.UNRESOLVED)
    sending_2 = await held(system, workers, "I-dispatched")
    await later.handle.result()

    # Version 2 is killed in the middle of a dispatch: the ledger settles it, nothing is resent.
    workers.kill("v2")
    release(workers, sending_2)
    await workers.start("v2", version_2)
    await sending_2.handle.result()
    sending_3 = await held(system, workers, "J-dispatched")  # still in flight at the rollback

    # A waiting invoice needs a worker of its own version, whatever else is polling.
    memory["v2"] = workers.resident_mib("v2")
    log.append(f"SIGTERM to an idle worker: exit 0 after {workers.stop('v1'):.1f} s")
    with pytest.raises((RPCError, TimeoutError)):
        async with asyncio.timeout(20):
            await asked.handle.query(InvoiceWorkflow.status, rpc_timeout=timedelta(seconds=10))
    await workers.start("v1")

    # --- roll back ---------------------------------------------------------------------------
    await make_current("v1", "roll back")
    # And version 1 could not continue an invoice of version 2: they stay where they are.
    assert "Nondeterminism" in await can_replay(None, asked_2, tmp_path)
    assert await open_invoices(client, QUEUE, two) == 3

    after = await deliver(system, "H-after")
    await after.handle.result()
    for invoice in (asked, asked_2):
        await system.approve(invoice.handle)
    release(workers, sending_3)
    day = system.erp.close_day()
    for invoice in (lost, lost_2):
        await ledger_answer(system, invoice, day)

    ran = {
        "v1": (asked, lost, sending, after),
        "v2": (later, automatic, asked_2, lost_2, sending_2, sending_3),
    }
    for name, invoices in ran.items():
        for invoice in invoices:
            log.append(await report(invoice, system, versions))
            assert await ran_on(invoice) == {name}, invoice.name
    # One send each, and one more for the two that the ledger released.
    assert system.sent() == 12
    assert len(await outcome_column(system)) == 6  # written by version 2 only
    log.append(f"resident memory of one worker, MiB: {memory}")
    log.append(f"build ids: {json.dumps(versions)}")
    print("\n".join(log))


@pytest.mark.services
async def test_versioning_can_be_turned_on_while_an_invoice_waits(
    system: System, workers: Workers
) -> None:
    system.task_queue = QUEUE
    with contextlib.suppress(TimeoutError, RPCError):  # no deployment yet on a new server
        await set_current(system.client, QUEUE, "", patience=2)
    await workers.start("v0", versioned=False)
    invoice = await deliver(system, "before-versioning", ask=True)
    await system.until(invoice.handle, Phase.AWAITING_REVIEW)
    workers.stop("v0")

    await workers.start("v1")
    await set_current(system.client, QUEUE, build_id())
    await system.approve(invoice.handle)
    result = await invoice.handle.result()

    assert result.state is FinalState.POSTED
    assert len(system.erp.ledger(invoice.reference)) == 1
    assert await ran_on(invoice) == {"v0", "v1"}


# --- a worker is stopped -------------------------------------------------------------------------


@pytest.mark.services
@pytest.mark.parametrize("answers", [True, False], ids=["it-finishes", "it-hangs"])
async def test_sigterm_during_a_dispatch(system: System, workers: Workers, answers: bool) -> None:
    await workers.start("v0", versioned=False)
    invoice = await held(system, workers, f"term-{answers}")

    stopping = asyncio.create_task(asyncio.to_thread(workers.stop, "v0"))
    if answers:  # the dispatch gets on while the worker is shutting down
        await asyncio.sleep(2)
        release(workers, invoice)
    seconds = await stopping
    state = await system.state(business_key(values_of(invoice_doc(invoice.number), "F001")))

    if answers:
        assert seconds < 10
        assert state is PostingState.CONFIRMED
    else:
        assert SHUTDOWN_LIMIT.total_seconds() <= seconds < GRACE
        assert state is PostingState.DISPATCHED
        release(workers, invoice)
    await workers.start("v0", versioned=False)
    result = await invoice.handle.result()
    assert result.state is FinalState.POSTED
    assert len(system.erp.ledger(invoice.reference)) == 1
    assert system.sent() == 1


@pytest.mark.services
@pytest.mark.parametrize("point", [Point.PARSE_BEFORE, Point.PREPARE_BEFORE])
async def test_a_stopped_worker_does_not_cancel_the_invoice(
    system: System, workers: Workers, point: Point
) -> None:
    await workers.start("v0", versioned=False)
    invoice = await held(system, workers, f"stopped-at-{point.name}", point)

    workers.stop("v0")
    release(workers, invoice)
    await workers.start("v0", versioned=False)

    assert (await invoice.handle.result()).state is FinalState.POSTED
    assert len(system.erp.ledger(invoice.reference)) == 1


@pytest.mark.services
async def test_the_worker_process_exits_while_a_model_call_hangs(
    system: System, tmp_path: Path
) -> None:
    """``python -m bap.workflow.worker`` itself. The model call runs in a thread."""
    page = tmp_path / "page.pdf"
    canvas = Canvas(str(page))
    canvas.drawString(72, 720, "Facture FA-1 Visserie Durand total 14,40 EUR")
    canvas.save()
    with socket.socket() as gateway:  # takes the request and never answers
        gateway.bind(("127.0.0.1", 0))
        gateway.listen()
        gateway.setblocking(False)
        env = environment(
            None,
            BAP_DATABASE_URL=system.database.dsn,
            BAP_ERP_URL=system.erp.url,
            BAP_TEMPORAL=TEMPORAL,
            BAP_TASK_QUEUE=system.task_queue,
            BAP_DOCUMENTS=str(system.documents.directory),
            BAP_GATEWAY_URL=f"http://127.0.0.1:{gateway.getsockname()[1]}",
        )
        process = subprocess.Popen([sys.executable, "-m", "bap.workflow.worker"], cwd=ROOT, env=env)
        try:
            document = system.documents.put(page.read_bytes())
            handle = await system.start(
                InvoiceInput(document=document, received_on=date(2026, 12, 2))
            )
            async with asyncio.timeout(60):
                call, _ = await asyncio.get_running_loop().sock_accept(gateway)
            with call:
                began = time.monotonic()
                process.terminate()
                assert await asyncio.to_thread(exit_code, process) == 0
                assert time.monotonic() - began < GRACE
        finally:
            process.kill()
            process.wait()
    description = await handle.describe()
    assert description.status is WorkflowExecutionStatus.RUNNING
