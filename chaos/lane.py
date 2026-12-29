"""One lane: its own ERP process, database schema, task queue and worker process.

A lane runs one invoice at a time, so every line of the ERP's ledger belongs to that run.
"""

import asyncio
import contextlib
import json
import os
import signal
import socket
import sqlite3
import sys
import time
import uuid
from collections.abc import AsyncGenerator
from dataclasses import asdict, dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

import httpx
from psycopg import AsyncConnection, sql
from pydantic import TypeAdapter
from temporalio.client import (
    Client,
    WorkflowExecutionStatus,
    WorkflowFailureError,
    WorkflowHandle,
)
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError

from bap.contracts import Mode
from bap.db.migrate import migrate
from bap.db.store import Database
from bap.erp_client import world_to_erp
from bap.workflow.documents import Documents
from bap.workflow.models import InvoiceInput, InvoiceResult, LedgerEvidence, Phase, Review
from bap.workflow.posting import business_key, reference_for, values_of
from bap.workflow.steps import Threshold
from bap.workflow.workflow import InvoiceWorkflow
from chaos import invoices, probe
from chaos.judge import (
    BAD,
    Breach,
    Delivery,
    Event,
    Invoice,
    Outcome,
    judge_facts,
    ledger_findings,
)
from chaos.matrix import COMMIT_DELAY, RIVALS, Cell, Plan, plan, reached
from chaos.naive import SCHEMA
from chaos.proxy import ReadFaults
from chaos.settings import DSN
from chaos.steps import check_for_real

ROOT = Path(__file__).parents[1]
RECEIVED_ON = date(2026, 12, 2)
# Long: a stalled machine can hold up one workflow task for most of a minute, and a run judged
# while it still moves reads as lost.
STUCK_AFTER = 240.0

_OBJECT = TypeAdapter(dict[str, object])
# A workflow that no longer answers takes this long to be given up.
ANSWER_WITHIN = 30.0
# What ``chaos.naive`` calls each plain loop.
_VARIANTS = {"naive retry": "retry", "search then retry": "search", "wait then search": "wait"}


def _plain(value: object) -> dict[str, object]:
    """As a result line holds it: decimals and dates as text."""
    return _OBJECT.validate_json(json.dumps(value, default=str))


Handle = WorkflowHandle[InvoiceWorkflow, InvoiceResult]


class TemporalLost(Exception):
    """Temporal did not answer during a run: what the run shows says nothing."""


async def temporal_alive(client: Client) -> bool:
    try:
        return await client.service_client.check_health(timeout=timedelta(seconds=10))
    except (RPCError, TimeoutError, OSError):
        return False


class WorkerFailed(Exception):
    """The worker process ended without the harness having killed it."""


class Discarded(Exception):
    """An attempt that says nothing about its cell. ``facts`` is what could still be read."""

    def __init__(self, reason: str, facts: dict[str, object]) -> None:
        super().__init__(reason)
        self.facts = facts


@dataclass(frozen=True)
class Job:
    system: str
    cell: Cell
    rep: int
    index: int
    """Position in the whole matrix. It names the invoice."""

    @property
    def key(self) -> str:
        return f"{self.system}|{self.cell.id}|{self.rep}"


@dataclass
class Record:
    system: str
    cell: str
    rep: int
    outcome: Outcome
    kills: int
    struck: bool
    """The planned fault really happened."""
    sends: int
    """Booking requests that reached the ERP."""
    entries: int
    """Ledger entries of the invoice itself, without a rival's."""
    rival: Outcome | None
    breaches: list[Breach]
    """What the ledger as a whole breaks and no person approved."""
    settle_s: float
    stuck: bool
    facts: dict[str, object]
    """What the judge was given, so that a later judge can judge the run again."""
    note: str = ""
    """Why the attempt that gave this result did not run to its end."""


@dataclass(frozen=True)
class _Invoice:
    input: InvoiceInput
    expected: Invoice
    key: str
    """The business key."""


@dataclass
class _Run:
    job: Job
    plan: Plan
    invoice: _Invoice
    rival: _Invoice | None
    deliveries: list[tuple[_Invoice, Handle]] = field(
        default_factory=list[tuple["_Invoice", "Handle"]]
    )
    """Every workflow started for this run, the first delivery first."""
    delivered: bool = False
    """The copy or the rival that the plan asks for has been delivered."""
    kills: int = 0
    struck_by_harness: bool = False
    taken_over: bool = False
    stuck: bool = False
    temporal_lost: bool = False
    closed_days: list[str] = field(default_factory=list[str])
    """Ledger days closed during the run, for a person's answer and for the judge."""


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextlib.asynccontextmanager
async def database_schema(name: str) -> AsyncGenerator[str]:
    create = sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name))
    drop = sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name))
    async with await AsyncConnection.connect(DSN, autocommit=True) as admin:
        await admin.execute(create)
    try:
        dsn = f"{DSN}?options={quote(f'-csearch_path={name}')}"
        await migrate(dsn)
        await Database(dsn).set_mode(Mode.AUTOMATIC, "chaos")
        async with await AsyncConnection.connect(dsn, autocommit=True) as connection:
            await connection.execute(SCHEMA.encode())
        yield dsn
    finally:
        async with await AsyncConnection.connect(DSN, autocommit=True) as admin:
            await admin.execute(drop)


class Lane:
    def __init__(self, directory: Path, client: Client, evidence: Path) -> None:
        self.directory = directory
        self.client = client
        self.evidence = evidence
        self.name = f"chaos_{uuid.uuid4().hex[:12]}"
        self.queue = self.name
        self.documents = Documents(directory / "documents")
        self.dsn = ""
        self.erp_port = free_port()
        self.erp_url = f"http://127.0.0.1:{self.erp_port}"
        self.http = httpx.AsyncClient(base_url=self.erp_url, timeout=10, trust_env=False)
        self.proxy = ReadFaults(directory, self.erp_port)
        self.erp: asyncio.subprocess.Process | None = None
        self.worker: asyncio.subprocess.Process | None = None
        self.worker_of = ""

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncGenerator["Lane"]:
        (self.directory / "recorded").mkdir(parents=True, exist_ok=True)
        threshold = Threshold(threshold=10, alpha=Decimal("0.01")).model_dump_json()
        (self.directory / "recorded" / "threshold.json").write_text(threshold)
        async with database_schema(self.name) as dsn:
            self.dsn = dsn
            try:
                await self._start_erp()
                await self.proxy.start()
                yield self
            finally:
                await self._stop_worker()
                await self.proxy.stop()
                await _kill(self.erp)
                await self.http.aclose()

    # --- processes ----------------------------------------------------------------------------

    async def _spawn(self, log: str, env: dict[str, str], *args: str) -> asyncio.subprocess.Process:
        with (self.directory / log).open("ab") as out:
            return await asyncio.create_subprocess_exec(
                sys.executable, "-m", *args, cwd=ROOT, env=env, stdout=out, stderr=out
            )

    async def _start_erp(self) -> None:
        env = _environment() | {
            "BAP_ERP_DB": str(self.directory / "erp.sqlite3"),
            "BAP_ERP_PORT": str(self.erp_port),
            "BAP_ERP_ADMIN": "1",
            "BAP_ERP_COMMIT_DELAY": str(COMMIT_DELAY),
        }
        self.erp = await self._spawn("erp.log", env, "services.erp")
        async with asyncio.timeout(60):
            while True:
                try:
                    (await self.http.get("/healthz")).raise_for_status()
                    return
                except httpx.TransportError:
                    if self.erp.returncode is not None:
                        raise RuntimeError((self.directory / "erp.log").read_text()) from None
                    await asyncio.sleep(0.05)

    async def _start_worker(self, system: str) -> None:
        args = (str(self.directory), self.dsn, self.proxy.url)
        if system == "workflow":
            module = ("chaos.worker", *args, self.queue)
        else:
            module = ("chaos.naive", *args, _VARIANTS[system])
        self.worker = await self._spawn("worker.log", _environment(), *module)
        self.worker_of = system

    async def _stop_worker(self) -> None:
        await _kill(self.worker)
        self.worker, self.worker_of = None, ""

    async def _supervise(self, run: _Run) -> None:
        """Start a new worker when the old one was killed by the run's strike."""
        assert self.worker is not None
        if self.worker.returncode is None:
            return
        if self.worker.returncode != -signal.SIGKILL:
            raise WorkerFailed(f"the worker stopped with {self.worker.returncode}")
        run.kills += 1
        await self._start_worker(run.job.system)

    async def _harness_kill(self, run: _Run) -> None:
        assert self.worker is not None
        self.worker.kill()
        await self.worker.wait()
        await self._supervise(run)

    async def reset(self) -> None:
        """After a failure of the harness: a new worker on a new task queue for the next run.

        A workflow that could not be terminated must never run again: it would post into the
        ledger of a later run.
        """
        await self._stop_worker()
        self.queue = f"{self.name}_{uuid.uuid4().hex[:6]}"

    # --- one run ------------------------------------------------------------------------------

    async def run(self, job: Job) -> Record:
        if self.worker_of != job.system or self.worker is None:
            await self._stop_worker()
            await self._start_worker(job.system)
        run = await self._prepare(job)
        started = time.monotonic()
        watcher = None
        try:
            worker_failed = ""
            try:
                async with asyncio.timeout(STUCK_AFTER + 60):
                    if job.system == "workflow":
                        watcher = asyncio.create_task(self._watch_temporal(run))
                        await self._drive_workflow(run)
                        if run.temporal_lost or not await temporal_alive(self.client):
                            raise TemporalLost
                    else:
                        await self._drive_loop(run)
            except WorkerFailed as error:
                if job.system == "workflow" and not await temporal_alive(self.client):
                    raise TemporalLost from error
                worker_failed = str(error)
            return await self._judge(run, time.monotonic() - started, worker_failed)
        except Exception as error:
            # Nothing more may be sent while the ledger is read.
            await self._stop_worker()
            return await self._rescue(run, error, time.monotonic() - started)
        finally:
            if watcher:
                watcher.cancel()
            for _, handle in run.deliveries:
                with contextlib.suppress(RPCError):  # it has finished
                    await handle.terminate("the run is over")
            # Nothing of this run may still be working when the next one empties the ERP: a
            # loop holds its job in memory, and a stuck workflow may have an activity running.
            if job.system != "workflow":
                await self._stop_worker()
                await self._sql("DELETE FROM naive_jobs")
            elif run.stuck:
                await self._stop_worker()

    def _invoice(self, number: str, quantity: int, plan: Plan, rival: bool) -> _Invoice:
        """Write what the steps will answer for a new document of this invoice."""
        answer = invoices.recorded(number, quantity, review_first=plan.review_first and not rival)
        content = f"invoice {number} of {quantity} for {self.name}"
        document = self.documents.put(content.encode())
        recorded = self.directory / "recorded"
        (recorded / f"{document}.json").write_text(answer.model_dump_json())
        if plan.action in RIVALS:
            # The person of the waiting cells is asked about something that concerns neither rule.
            asked = "bank_account" if plan.review_first and not rival else ""
            check_for_real(recorded, document, asked)
        assert answer.xml is not None
        values = values_of(answer.xml, answer.supplier_id)
        assert values.supplier_id is not None
        assert values.total_net is not None
        assert values.total_vat is not None
        assert values.total_gross is not None
        assert values.issue_date is not None
        assert values.currency is not None
        quantities: dict[str, Decimal] = {}
        prices: dict[str, Decimal] = {}
        for line in answer.xml.lines:
            assert line.article.value is not None
            assert line.quantity.value is not None
            assert line.unit_price.value is not None
            article = line.article.value
            prices[article] = line.unit_price.value
            quantities[article] = quantities.get(article, Decimal(0)) + line.quantity.value
        expected = Invoice(
            number,
            values.supplier_id,
            values.issue_date,
            values.currency,
            values.total_net,
            values.total_vat,
            values.total_gross,
            quantities,
            prices,
        )
        return _Invoice(
            InvoiceInput(document=document, received_on=RECEIVED_ON),
            expected,
            business_key(values),
        )

    async def _prepare(self, job: Job) -> _Run:
        chosen = plan(job.system, job.cell, job.rep)
        number = f"FA-{job.index:06d}"
        rival = None
        if chosen.action in RIVALS:
            invoice = self._invoice(number, invoices.CONTESTED, chosen, rival=False)
            if chosen.action == "rival_number":
                rival = self._invoice(f"{number}-B", invoices.CONTESTED, chosen, rival=True)
            else:
                rival = self._invoice(number, invoices.SAME_NUMBER, chosen, rival=True)
        else:
            quantity = invoices.QUANTITIES[job.index % len(invoices.QUANTITIES)]
            invoice = self._invoice(number, quantity, chosen, rival=False)
        # What earlier runs posted is gone from the ERP, so our rows of it must go too: the
        # workflow counts its own postings as billed goods.
        await self._sql("DELETE FROM postings")
        (await self.http.post("/admin/reset")).raise_for_status()
        world = world_to_erp(invoices.books())
        (await self.http.post("/admin/load", json=world)).raise_for_status()
        if chosen.behaviour != "none":
            fault = {
                "reference": reference_for(invoice.key),
                "kind": chosen.behaviour,
                "delay": chosen.delay,
            }
            for _ in range(chosen.repeats):
                (await self.http.post("/admin/faults", json=fault)).raise_for_status()
        strike = {} if chosen.strike is None else asdict(chosen.strike)
        probe.arm(
            self.directory,
            {"run": job.key, "reads": chosen.reads, "reads_for": chosen.reads_for} | strike,
        )
        self.proxy.failed = 0
        return _Run(job, chosen, invoice, rival)

    # --- driving the workflow -----------------------------------------------------------------

    async def _start(self, run: _Run, invoice: _Invoice, workflow_id: str) -> None:
        handle = await self.client.start_workflow(
            InvoiceWorkflow.run,
            invoice.input,
            id=workflow_id,
            task_queue=self.queue,
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
        )
        assert handle.result_run_id is not None
        pinned = self.client.get_workflow_handle_for(
            InvoiceWorkflow.run, workflow_id, run_id=handle.result_run_id
        )
        run.deliveries.append((invoice, pinned))

    async def _interfere(self, run: _Run) -> None:
        """What the plan has the harness do to the first delivery: now is the moment."""
        run.delivered = True
        first = run.deliveries[0][1]
        if run.plan.action == "cancel":
            await first.cancel()
        elif run.rival:
            await self._start(run, run.rival, f"{first.id}-rival")
        else:
            copy = first.id if run.plan.action == "same" else f"{first.id}-again"
            # Temporal refuses a second run under the same id while the first one runs.
            with contextlib.suppress(WorkflowAlreadyStartedError):
                await self._start(run, run.invoice, copy)

    async def _state(self, handle: Handle) -> str:
        """``closed``, ``waiting``, ``unresolved``, ``reconciling`` or ``busy``. Only says when
        to act.
        """
        try:
            async with asyncio.timeout(3):
                if (await handle.describe()).status is not WorkflowExecutionStatus.RUNNING:
                    return "closed"
                phase = (await handle.query(InvoiceWorkflow.status)).phase
        except (TimeoutError, RPCError):
            return "busy"
        if phase is Phase.AWAITING_REVIEW:
            return "waiting"
        if phase in (Phase.UNRESOLVED, Phase.RECONCILING):
            return phase.value
        return "busy"

    async def _answer(self, handle: Handle, approve: bool) -> None:
        """Answer the open question, as a person who has just read it."""
        # Refused or lost when the worker dies meanwhile; the next round asks again.
        with contextlib.suppress(Exception):
            async with asyncio.timeout(20):
                status = await handle.query(InvoiceWorkflow.status)
                review = Review(
                    question=status.question, approve=approve, name="Claire", reason="looked at it"
                )
                await handle.execute_update(  # pyright: ignore[reportUnknownMemberType]
                    InvoiceWorkflow.review,
                    review,
                )

    async def _approved(self, handle: Handle) -> bool:
        """Whether the workflow has taken an approval: its own note says so, not our call."""
        events = await self._events([handle.id])
        return any(actor != "system" and action == "approved" for actor, action, _ in events)

    async def _answer_ledger(self, run: _Run, handle: Handle) -> None:
        """Close the day and answer from it, as a person does about an unresolved posting."""
        with contextlib.suppress(Exception):  # asked again in the next round
            async with asyncio.timeout(20):
                status = await handle.query(InvoiceWorkflow.status)
                closed = await self.http.post("/admin/close-day")
                closed.raise_for_status()
                run.closed_days.append(closed.json()["JOUR"])
                evidence = LedgerEvidence(
                    attempt=status.attempt,
                    name="Claire",
                    day=date.fromisoformat(run.closed_days[-1]),
                    reason="read the closed ledger",
                )
                await handle.execute_update(  # pyright: ignore[reportUnknownMemberType]
                    InvoiceWorkflow.resolve,
                    evidence,
                )

    async def _watch_temporal(self, run: _Run) -> None:
        while True:
            if not await temporal_alive(self.client):
                run.temporal_lost = True
            await asyncio.sleep(1)

    async def _take_over(self, run: _Run) -> None:
        """Terminate the first run while its posting is in flight and deliver it again."""
        first = run.deliveries[0][1]
        if await self._state(first) != "reconciling":
            return
        await first.terminate("an operator starts the invoice again")
        run.taken_over = True
        await self._start(run, run.invoice, first.id)

    async def _drive_workflow(self, run: _Run) -> None:
        """Until every delivery is finished or unresolved, with a person who answers reviews.

        The person rejects, so that "waiting for a person" becomes a row in our database. In
        the cells about waiting the person first approves the first delivery.
        """
        await self._start(run, run.invoice, f"{self.queue}-{run.invoice.expected.number}")
        deadline = time.monotonic() + STUCK_AFTER
        while time.monotonic() < deadline:
            await asyncio.sleep(0.15)
            if run.temporal_lost:
                raise TemporalLost
            await self._supervise(run)
            if run.plan.takeover and not run.taken_over:
                await self._take_over(run)
                continue
            strike = run.plan.strike
            struck = (self.directory / probe.STRUCK).exists()
            if strike and strike.action == "deliver" and struck and not run.delivered:
                await self._interfere(run)
                continue
            states = [await self._state(handle) for _, handle in run.deliveries]
            # The probe holds the first delivery until the copy has started, or until the
            # rival has gone as far as it goes on its own: the worst moment for the two.
            rival_busy = run.rival is not None and run.delivered and states[-1] == "busy"
            if run.delivered and not rival_busy:
                (self.directory / probe.DELIVERED).touch()
            again = run.plan.action == "cancel" and not run.plan.alone
            if again and run.delivered and len(run.deliveries) == 1:
                # A cancelled run follows its posting: it ends only after the ledger answer.
                if states == ["unresolved"]:
                    await self._answer_ledger(run, run.deliveries[0][1])
                elif states == ["closed"]:
                    # Under the same id the new run takes over what was left unresolved;
                    # under a new id it is a second delivery and finds the invoice taken.
                    first = run.deliveries[0][1].id
                    next_id = first if run.plan.behaviour == "lost_request" else f"{first}-again"
                    await self._start(run, run.invoice, next_id)
                continue
            if all(state in ("closed", "unresolved") for state in states):
                if run.plan.harness == "finished" and not run.delivered:
                    await self._interfere(run)
                    continue
                return
            for position, ((_, handle), state) in enumerate(
                zip(run.deliveries, states, strict=True)
            ):
                if state != "waiting":
                    continue
                if run.plan.harness == "waiting" and not run.struck_by_harness:
                    run.struck_by_harness = True
                    if run.plan.action == "kill":
                        await self._harness_kill(run)
                    else:
                        await self._interfere(run)
                    break
                if position == 0 and rival_busy:
                    continue
                approve = position == 0 and run.plan.review_first
                await self._answer(handle, approve and not await self._approved(handle))
        run.stuck = True

    # --- driving the plain loops --------------------------------------------------------------

    async def _sql(self, statement: str, *values: object) -> list[tuple[object, ...]]:
        async with await AsyncConnection.connect(self.dsn) as connection:
            cursor = await connection.execute(statement.encode(), values)
            return await cursor.fetchall() if cursor.description else []

    async def _deliver_job(self, invoice: _Invoice) -> None:
        await self._sql(
            "INSERT INTO naive_jobs (document, received_on) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            invoice.input.document,
            invoice.input.received_on,
        )

    async def _drive_loop(self, run: _Run) -> None:
        await self._deliver_job(run.invoice)
        deadline = time.monotonic() + STUCK_AFTER
        while time.monotonic() < deadline:
            await asyncio.sleep(0.05)
            await self._supervise(run)
            strike = run.plan.strike
            struck = (self.directory / probe.STRUCK).exists()
            if strike and strike.action == "deliver" and struck and not run.delivered:
                run.delivered = True
                await self._deliver_job(run.rival or run.invoice)
                # The loop does one job at a time: it cannot start this one before it goes on.
                (self.directory / probe.DELIVERED).touch()
            open_jobs = await self._sql(
                "SELECT 1 FROM naive_jobs WHERE status NOT IN ('done', 'failed')"
            )
            if open_jobs:
                continue
            if run.plan.harness == "finished" and not run.delivered:
                run.delivered = True
                await self._deliver_job(run.rival or run.invoice)
                await asyncio.sleep(0.3)  # a loop that would take it up again has begun to
                continue
            # A strike on the last point comes just after the job is marked.
            await asyncio.sleep(0.3)
            await self._supervise(run)
            struck = (self.directory / probe.STRUCK).exists()
            if strike and strike.action == "deliver" and struck and not run.delivered:
                continue
            return
        run.stuck = True

    # --- judging ------------------------------------------------------------------------------

    async def _late_commits_land(self) -> None:
        uri = f"file:{self.directory / 'erp.sqlite3'}?mode=ro"
        async with asyncio.timeout(30):
            while True:
                connection = sqlite3.connect(uri, uri=True)
                try:
                    (pending,) = connection.execute("SELECT count(*) FROM pending").fetchone()
                finally:
                    connection.close()
                if not pending:
                    return
                await asyncio.sleep(0.1)

    async def _rows(self, run: _Run, invoice: _Invoice) -> dict[str, object]:
        """What our database holds about one invoice of the run."""
        if run.job.system != "workflow":
            [(status, sends)] = await self._sql(
                "SELECT status, sends FROM naive_jobs WHERE document = %s", invoice.input.document
            )
            return {"job": {"status": status, "sends": sends}}
        postings = await self._sql(
            "SELECT state, attempt, detail FROM postings WHERE business_key = %s", invoice.key
        )
        ids = [handle.id for of, handle in run.deliveries if of == invoice]
        return {"postings": postings, "events": await self._events(ids)}

    async def _events(self, workflow_ids: list[str]) -> list[Event]:
        rows = await self._sql(
            "SELECT actor, action, data FROM events WHERE workflow_id = ANY(%s) ORDER BY id",
            workflow_ids,
        )
        return [(str(actor), str(action), _object(data)) for actor, action, data in rows]

    async def _deliveries(self, run: _Run, expected: list[_Invoice]) -> list[Delivery]:
        """How each workflow of the run ended, or what it shows if it still runs."""
        found: list[Delivery] = []
        for invoice, handle in run.deliveries:
            position = expected.index(invoice)
            async with asyncio.timeout(ANSWER_WITHIN):
                status = (await handle.describe()).status
            assert status is not None
            delivery = Delivery(status.name, invoice=position)
            if status is WorkflowExecutionStatus.RUNNING:
                # Without an answer to the query the judge sees no open question.
                with contextlib.suppress(RPCError, TimeoutError):
                    async with asyncio.timeout(ANSWER_WITHIN):
                        shown = await handle.query(InvoiceWorkflow.status)
                    delivery = replace(
                        delivery,
                        phase=shown.phase,
                        question=shown.question,
                        attempt=shown.attempt,
                    )
            else:
                try:
                    async with asyncio.timeout(ANSWER_WITHIN):
                        result = await handle.result()
                    delivery = replace(delivery, state=result.state, reason=result.reason)
                except WorkflowFailureError as error:
                    delivery = replace(delivery, reason=str(error.cause))
            found.append(delivery)
        return found

    async def _ledger(self, run: _Run) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        """Close the day, then the journals of every day of the run and the ERP's audit trail."""
        closed = await self.http.post("/admin/close-day")
        closed.raise_for_status()
        lines: list[dict[str, object]] = []
        for day in [*run.closed_days, closed.json()["JOUR"]]:
            journal = await self.http.get(f"/api/journal/{date.fromisoformat(day).isoformat()}")
            journal.raise_for_status()
            lines += journal.json()["LIGNES"]
        audit = (await self.http.get("/admin/audit")).json()["EVENTS"]
        return lines, audit

    async def _gather(
        self, run: _Run, deliveries: bool, worker_failed: str
    ) -> tuple[dict[str, object], list[dict[str, object]]]:
        """Everything the judge needs, as JSON holds it, and the ERP's audit trail."""
        await self._late_commits_land()
        # A copy or a rival that was never delivered has no records.
        expected = [run.invoice] + ([run.rival] if run.rival and run.delivered else [])
        ended = await self._deliveries(run, expected) if deliveries else []
        journal, audit = await self._ledger(run)
        ids = dict.fromkeys(handle.id for _, handle in run.deliveries)
        books: list[dict[str, object]] = [{} for _ in expected]
        trails: list[list[Event]] = []
        try:
            books = [await self._rows(run, invoice) for invoice in expected]
            trails = [await self._events([workflow_id]) for workflow_id in ids]
        except Exception:
            if deliveries:
                raise
            # A failed attempt: the ledger is judged even if our database no longer answers.
        chosen = run.plan
        sends = sum(
            e["event"] == "request" and e["method"] == "POST" and e["path"] == "/api/ecritures"
            for e in audit
        )
        facts: dict[str, object] = {
            "invoices": [asdict(invoice.expected) for invoice in expected],
            "journal": journal,
            "commits": sum(event["event"] == "commit" for event in audit),
            "books": books,
            "trails": trails,
            "deliveries": [asdict(delivery) for delivery in ended],
            "plan": {
                "cancels": chosen.action == "cancel",
                "takeover": chosen.takeover,
                "held_explained": chosen.action in (*RIVALS, "same", "new", "cancel")
                or chosen.behaviour == "reject",
                "review_first": chosen.review_first,
            },
            "outage": bool(chosen.reads) and self.proxy.failed > 0,
            "sends": sends,
            "worker_failed": bool(worker_failed),
        }
        return _plain(facts), audit

    async def _judge(self, run: _Run, settled: float, worker_failed: str) -> Record:
        workflow = run.job.system == "workflow"
        facts, audit = await self._gather(run, workflow, worker_failed)
        return self._record(run, facts, audit, settled, worker_failed)

    async def _rescue(self, run: _Run, error: Exception, settled: float) -> Record:
        """An attempt that failed is a result if its ledger already shows a defect."""
        reason = repr(error)
        try:
            facts, audit = await self._gather(run, False, "")
        except Exception as other:
            raise Discarded(f"{reason}; the evidence was not read: {other!r}", {}) from error
        if not ledger_findings(facts):
            raise Discarded(reason, facts) from error
        return self._record(run, facts, audit, settled, f"found in a failed attempt: {reason}")

    def _record(
        self,
        run: _Run,
        facts: dict[str, object],
        audit: list[dict[str, object]],
        settled: float,
        note: str,
    ) -> Record:
        verdict = judge_facts(facts)
        rival = verdict.outcomes[1] if len(verdict.outcomes) > 1 else None
        record = Record(
            system=run.job.system,
            cell=run.job.cell.id,
            rep=run.job.rep,
            outcome=verdict.outcomes[0],
            kills=run.kills,
            struck=self._struck(run, any(e["event"] == "fault" for e in audit)),
            sends=int(str(facts["sends"])),
            entries=verdict.entries,
            rival=rival,
            breaches=verdict.breaches,
            settle_s=round(settled, 2),
            stuck=run.stuck,
            facts=facts,
            note=note,
        )
        shown = (*BAD, Outcome.DISCREPANT)
        if any(o in shown for o in verdict.outcomes) or verdict.breaches or run.stuck or note:
            self.evidence.mkdir(parents=True, exist_ok=True)
            name = f"{run.job.system}-{run.job.cell.id}-{run.job.rep}".replace("/", "_")
            body = asdict(record) | {"audit": audit}
            (self.evidence / f"{name}.json").write_text(json.dumps(body, indent=1, default=str))
        return record

    def _struck(self, run: _Run, fault_taken: bool) -> bool:
        if (self.directory / probe.GAVE_UP).exists():
            return False  # the run went on before the other delivery had its turn
        return reached(run.plan, self._own_fault(run, fault_taken), fault_taken)

    def _own_fault(self, run: _Run, fault_taken: bool) -> bool:
        chosen = run.plan
        if chosen.reads:
            return self.proxy.failed > 0
        if chosen.harness:
            return run.struck_by_harness or run.delivered
        if chosen.strike and chosen.strike.action == "kill":
            return (self.directory / probe.STRUCK).exists() and run.kills > 0
        if chosen.strike:
            return run.delivered
        return fault_taken


def _object(data: object) -> dict[str, object]:
    return _OBJECT.validate_python(data)


def _environment() -> dict[str, str]:
    """Without the settings of the developer's shell, and without any model key."""
    kept = ("BAP_DATABASE_URL", "BAP_TEMPORAL")
    return {
        name: value
        for name, value in os.environ.items()
        if name in kept or not name.startswith(("BAP_", "ANTHROPIC"))
    }


async def _kill(process: asyncio.subprocess.Process | None) -> None:
    if process is not None and process.returncode is None:
        process.kill()
        await process.wait()
