"""One isolated system per test: a database schema, an ERP process, a task queue and workers."""

import asyncio
import contextlib
import json
import os
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

from psycopg import AsyncConnection, sql
from temporalio.client import Client, WorkflowHandle
from temporalio.service import RPCError

from bap.contracts import (
    CheckName,
    CheckResult,
    CheckStatus,
    Field,
    InvoiceDoc,
    InvoiceLine,
    InvoiceReading,
    Mode,
    OrderLink,
    PartyFields,
    PostingState,
    Records,
    VatRow,
)
from bap.db import DEFAULT_DSN
from bap.db.migrate import migrate
from bap.db.store import Database
from bap.match import run_checks
from bap.workflow.activities import ReadingActivities
from bap.workflow.documents import Documents
from bap.workflow.models import InvoiceInput, InvoiceResult, Phase, Review, Status
from bap.workflow.posting import reference_for
from bap.workflow.posting_activities import PostingActivities, Timing
from bap.workflow.probes import Probe, no_probe
from bap.workflow.steps import Recorded, RecordedSteps, Threshold
from bap.workflow.worker import connect, make_worker
from bap.workflow.workflow import InvoiceWorkflow

sys.path.append(str(Path(__file__).parents[1] / "erp"))
from erp_harness import Erp, world

HISTORIES = Path(__file__).parent / "histories"
DSN = os.environ.get("BAP_DATABASE_URL", DEFAULT_DSN)
TEMPORAL = os.environ.get("BAP_TEMPORAL", "127.0.0.1:7233")
# Generous enough that a busy machine does not turn a slow send into a different test.
TIMING = Timing(commit_delay=1.0, margin=4.5, poll=0.2, http_timeout=1.5, send_deadline=3.0)

Handle = WorkflowHandle[InvoiceWorkflow, InvoiceResult]


def checks(**statuses: CheckStatus) -> tuple[CheckResult, ...]:
    """The eleven checks, confirmed unless named."""
    return tuple(
        CheckResult(
            name=name, status=statuses.get(name.value, CheckStatus.CONFIRMED), reason="recorded"
        )
        for name in CheckName
    )


def invoice_doc(number: str = "FA-2026-101", *, order: str | None = "CDE-1") -> InvoiceDoc:
    """100 screws of order CDE-1: 12.00 before VAT."""
    return InvoiceDoc(
        document_type=Field(value="380"),
        number=Field(value=number),
        issue_date=Field(value=date(2026, 12, 1)),
        currency=Field(value="EUR"),
        order_references=() if order is None else (Field[str](value=order),),
        lines=(
            InvoiceLine(
                article=Field(value="VIS-8"),
                quantity=Field(value=Decimal("100")),
                unit_price=Field(value=Decimal("0.12")),
                net=Field(value=Decimal("12.00")),
            ),
        ),
        total_net=Field(value=Decimal("12.00")),
        total_vat=Field(value=Decimal("2.40")),
        total_gross=Field(value=Decimal("14.40")),
    )


def full_doc(number: str = "FA-2026-101", quantity: int = 150) -> InvoiceDoc:
    """An invoice for screws of order CDE-1 that passes the real checks on a fresh ERP.

    The order has 600 accepted and 400 billed.
    """
    net = (quantity * Decimal("0.12")).quantize(Decimal("0.01"))
    vat = (net * Decimal("0.2")).quantize(Decimal("0.01"))
    return InvoiceDoc(
        document_type=Field(value="380"),
        number=Field(value=number),
        issue_date=Field(value=date(2026, 12, 1)),
        currency=Field(value="EUR"),
        supplier=PartyFields(
            name=Field(value="Visserie Durand"),
            siren=Field(value="732829320"),
            vat_id=Field(value="FR44732829320"),
        ),
        buyer=PartyFields(name=Field(value="Atelier Martin"), siren=Field(value="552100554")),
        order_references=(Field[str](value="CDE-1"),),
        lines=(
            InvoiceLine(
                article=Field(value="VIS-8"),
                description=Field(value="Vis inox 8 mm"),
                quantity=Field(value=Decimal(quantity)),
                unit_price=Field(value=Decimal("0.12")),
                vat_rate=Field(value=Decimal("20")),
                net=Field(value=net),
            ),
        ),
        vat_table=(
            VatRow(rate=Field(value=Decimal("20")), base=Field(value=net), tax=Field(value=vat)),
        ),
        total_net=Field(value=net),
        total_vat=Field(value=vat),
        total_gross=Field(value=net + vat),
        ibans=(Field[str](value="FR1420041010050500013M02606"),),
    )


class RealChecks(RecordedSteps):
    """Recorded reading, judged by the matching code."""

    async def run_checks(
        self,
        document: str,
        reading: InvoiceReading,
        records: Records,
        received_on: date,
        link: OrderLink | None,
    ) -> tuple[CheckResult, ...]:
        return run_checks(reading, records, received_on, link)


KEY = "F001|FA2026101|EUR|14.4"
REFERENCE = reference_for(KEY)


class System:
    def __init__(self, directory: Path, database: Database, erp: Erp, client: Client) -> None:
        self.database = database
        self.erp = erp
        self.client = client
        self.documents = Documents(directory / "documents")
        self.recorded = directory / "recorded"
        self.recorded.mkdir()
        self.task_queue = f"test-{uuid.uuid4().hex}"
        self.started: list[Handle] = []
        self.steps = RecordedSteps(self.recorded)
        self.certify(0)

    def certify(self, threshold: int | None) -> None:
        body = Threshold(threshold=threshold, alpha=Decimal("0.01")).model_dump_json()
        (self.recorded / "threshold.json").write_text(body)

    def invoice(
        self,
        *,
        doc: InvoiceDoc | None = None,
        results: tuple[CheckResult, ...] | None = None,
        supplier_id: str | None = "F001",
        link: OrderLink | None = None,
        linked: tuple[CheckResult, ...] | None = None,
        content: bytes = b"an invoice",
    ) -> InvoiceInput:
        document = self.documents.put(content)
        answer = Recorded(
            supplier_id=supplier_id,
            xml=doc or invoice_doc(),
            checks=results or checks(),
            link=link,
            checks_with_link=linked,
        )
        (self.recorded / f"{document}.json").write_text(answer.model_dump_json())
        return InvoiceInput(document=document, received_on=date(2026, 12, 2))

    def posting_activities(
        self, probe: Probe = no_probe, timing: Timing = TIMING
    ) -> PostingActivities:
        return PostingActivities(self.database, self.steps, self.erp.url, timing, probe)

    def judge_for_real(self) -> None:
        self.steps = RealChecks(self.recorded)

    @asynccontextmanager
    async def worker(self, probe: Probe = no_probe) -> AsyncIterator[None]:
        reading = ReadingActivities(
            self.database,
            self.steps,
            self.documents,
            self.erp.url,
            probe,
        )
        posting = self.posting_activities(probe)
        async with make_worker(self.client, self.task_queue, reading, posting):
            yield

    async def start(self, invoice: InvoiceInput, workflow_id: str = "") -> Handle:
        handle = await self.client.start_workflow(
            InvoiceWorkflow.run,
            invoice,
            id=workflow_id or f"invoice-{uuid.uuid4().hex}",
            task_queue=self.task_queue,
        )
        self.started.append(handle)
        return handle

    async def terminate_unfinished(self) -> None:
        """A workflow left waiting would stay in Temporal's memory for good."""
        for handle in self.started:
            with contextlib.suppress(RPCError):  # it has finished
                await handle.terminate("the test is over")

    async def until(self, handle: Handle, phase: Phase) -> Status:
        async with asyncio.timeout(90):
            while True:
                status = await handle.query(InvoiceWorkflow.status)
                if status.phase is phase:
                    return status
                await asyncio.sleep(0.05)

    async def until_detail(self, handle: Handle, part: str) -> Status:
        async with asyncio.timeout(90):
            while True:
                status = await handle.query(InvoiceWorkflow.status)
                if status.phase is Phase.AWAITING_REVIEW and part in status.detail:
                    return status
                await asyncio.sleep(0.05)

    async def answer(self, handle: Handle, approve: bool = True, **changes: object) -> Review:
        """A review of the question that is open now."""
        status = await handle.query(InvoiceWorkflow.status)
        review = Review(
            question=status.question, approve=approve, name="Claire", reason="looked at it"
        )
        return review.model_copy(update=changes)

    async def approve(self, handle: Handle, approve: bool = True) -> None:
        review = await self.answer(handle, approve)
        await handle.execute_update(InvoiceWorkflow.review, review)

    def sent(self) -> int:
        """Booking requests that reached the ERP."""
        return self.erp.requests("POST", "/api/ecritures")

    async def state(self, key: str = KEY) -> PostingState:
        posting = await self.database.posting(key)
        assert posting is not None
        return posting.state


async def capture(handle: Handle, path: str) -> None:
    """With BAP_CAPTURE_HISTORIES=1, keep this run for the replay test."""
    if not os.environ.get("BAP_CAPTURE_HISTORIES"):
        return
    history = (await handle.fetch_history()).to_json_dict()
    HISTORIES.mkdir(exist_ok=True)
    text = json.dumps(_scrub(history), indent=1, sort_keys=True)
    (HISTORIES / f"{path}.json").write_text(text + "\n")


def _scrub(node: object) -> object:
    """Stack traces and worker names would publish paths and the name of this machine."""
    if isinstance(node, dict):
        return {
            key: "bap-test" if key in ("identity", "workerIdentity") else _scrub(value)
            for key, value in node.items()
            if key not in ("stackTrace", "stickyAttributes", "workerVersion")
        }
    if isinstance(node, list):
        return [_scrub(value) for value in node]
    return node


@asynccontextmanager
async def database_schema(mode: Mode = Mode.AUTOMATIC) -> AsyncIterator[Database]:
    name = f"test_{uuid.uuid4().hex}"
    create = sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name))
    drop = sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name))
    async with await AsyncConnection.connect(DSN, autocommit=True) as admin:
        await admin.execute(create)
    try:
        dsn = f"{DSN}?options={quote(f'-csearch_path={name}')}"
        await migrate(dsn)
        database = Database(dsn)
        await database.set_mode(mode, "test")
        yield database
    finally:
        async with await AsyncConnection.connect(DSN, autocommit=True) as admin:
            await admin.execute(drop)


@asynccontextmanager
async def running_system(directory: Path) -> AsyncIterator[System]:
    erp = Erp(directory)
    erp.start()
    try:
        erp.load(world())
        client = await connect(TEMPORAL, identity="bap-test")
        async with database_schema() as database:
            system = System(directory, database, erp, client)
            try:
                yield system
            finally:
                await system.terminate_unfinished()
    finally:
        erp.kill()
        erp.http.close()


def raise_at(point: str) -> Callable[[str], Awaitable[None]]:
    async def probe(name: str) -> None:
        if name == point:
            raise RuntimeError(f"injected at {point}")

    return probe


def names(events: Sequence[object]) -> list[str]:
    return [str(getattr(event, "action", "")) for event in events]
