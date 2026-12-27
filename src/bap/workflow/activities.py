"""Activities that read, judge and record. None of them writes to the ERP."""

import asyncio
import contextlib
import json
from collections.abc import AsyncGenerator

from pydantic import JsonValue, TypeAdapter
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from bap.contracts import (
    CheckName,
    CheckStatus,
    InvoiceDoc,
    InvoiceReading,
    Records,
)
from bap.db.store import Database, Event
from bap.erp_client import ErpClient
from bap.risk.decide import decide
from bap.workflow.documents import Documents
from bap.workflow.models import Decided, InvoiceInput, Matched, Note
from bap.workflow.posting import values_of
from bap.workflow.probes import Point, Probe, no_probe
from bap.workflow.steps import Steps

HEARTBEAT_EVERY = 1.0
_DATA = TypeAdapter(dict[str, JsonValue])


@contextlib.asynccontextmanager
async def _heartbeats() -> AsyncGenerator[None]:
    async def beat() -> None:
        while True:
            activity.heartbeat()
            await asyncio.sleep(HEARTBEAT_EVERY)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class _Beating(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> object:
        async with _heartbeats():
            return await super().execute_activity(input)


class Heartbeats(Interceptor):
    """Every activity heartbeats from its own task, whether or not it makes progress."""

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _Beating(next)


async def load_records(erp: ErpClient, supplier_id: str | None) -> Records:
    """The books of one supplier. An unknown supplier has none."""
    buyer = await erp.buyer()
    supplier = None if supplier_id is None else await erp.supplier(supplier_id)
    if supplier is None:
        return Records(buyer=buyer, suppliers=(), catalogue=(), orders=())
    orders = await erp.orders(supplier.supplier_id)
    return Records(
        buyer=buyer,
        suppliers=(supplier,),
        catalogue=await erp.catalogue(supplier.supplier_id),
        orders=orders,
        receipts=tuple([r for order in orders for r in await erp.receipts(order.number)]),
        invoices=await erp.invoices(supplier.supplier_id),
    )


class ReadingActivities:
    def __init__(
        self,
        database: Database,
        steps: Steps,
        documents: Documents,
        erp_url: str,
        probe: Probe = no_probe,
    ) -> None:
        self.database = database
        self.steps = steps
        self.documents = documents
        self.erp_url = erp_url
        self.probe = probe

    @activity.defn
    async def receive(self, invoice: InvoiceInput) -> None:
        await self.probe(Point.RECEIVE_BEFORE)
        try:
            self.documents.get(invoice.document)
        except (FileNotFoundError, ValueError) as error:
            raise ApplicationError(str(error), type="DocumentMissing", non_retryable=True) from None
        info = activity.info()
        await self.database.record(
            Event(
                workflow_id=str(info.workflow_id),
                step=f"{info.workflow_run_id}:received",
                actor="system",
                action="received",
                data=invoice.model_dump(mode="json"),
            )
        )
        await self.probe(Point.RECEIVE_AFTER)

    @activity.defn
    async def parse(self, invoice: InvoiceInput) -> InvoiceDoc | None:
        await self.probe(Point.PARSE_BEFORE)
        doc = await self.steps.read_xml(invoice.document)
        await self.probe(Point.PARSE_AFTER)
        return doc

    @activity.defn
    async def extract(self, invoice: InvoiceInput) -> InvoiceDoc | None:
        await self.probe(Point.EXTRACT_BEFORE)
        doc = await self.steps.read_page(invoice.document)
        await self.probe(Point.EXTRACT_AFTER)
        return doc

    @activity.defn
    async def verify(
        self, invoice: InvoiceInput, xml: InvoiceDoc | None, page: InvoiceDoc | None
    ) -> InvoiceReading:
        await self.probe(Point.VERIFY_BEFORE)
        bindings = await self.steps.verify_bindings(invoice.document, xml, page)
        reading = InvoiceReading(xml=xml, page=page, bindings=bindings)
        await self.probe(Point.VERIFY_AFTER)
        return reading

    @activity.defn
    async def match(self, invoice: InvoiceInput, reading: InvoiceReading) -> Matched:
        await self.probe(Point.MATCH_BEFORE)
        document = invoice.document
        supplier_id = await self.steps.identify_supplier(document, reading)
        async with ErpClient(self.erp_url) as erp:
            records = await load_records(erp, supplier_id)
        link = None
        checks = await self.steps.run_checks(document, reading, records, invoice.received_on, link)
        unlinked = any(
            c.name is CheckName.ORDER_LINK and c.status is CheckStatus.MISSING for c in checks
        )
        if unlinked:
            link = await self.steps.find_orders(document, reading, records)
            if link is not None:
                checks = await self.steps.run_checks(
                    document, reading, records, invoice.received_on, link
                )
        source = reading.xml or reading.page
        assert source is not None
        await self.probe(Point.MATCH_AFTER)
        return Matched(values=values_of(source, supplier_id), checks=checks, link=link)

    @activity.defn
    async def decide(self, matched: Matched) -> Decided:
        await self.probe(Point.DECIDE_BEFORE)
        certified = await self.steps.current_threshold()
        settings = await self.database.settings()
        decision = decide(matched.checks, certified.threshold, certified.alpha)
        await self.probe(Point.DECIDE_AFTER)
        return Decided(decision=decision, mode=settings.mode, kill_switch=settings.kill_switch)

    @activity.defn
    async def record(self, note: Note) -> None:
        await self.probe(Point.RECORD_BEFORE)
        info = activity.info()
        await self.database.record(
            Event(
                workflow_id=str(info.workflow_id),
                step=f"{info.workflow_run_id}:{note.step}",
                actor=note.actor,
                action=note.action,
                data=_DATA.validate_python(json.loads(note.data)),
            )
        )
        await self.probe(Point.RECORD_AFTER)
