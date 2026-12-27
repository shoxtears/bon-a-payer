"""Activities that read, judge and record. None of them writes to the ERP."""

import asyncio
import contextlib
import json
from collections.abc import AsyncGenerator, Sequence

from pydantic import JsonValue, TypeAdapter
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from bap.contracts import (
    CheckName,
    CheckStatus,
    InvoiceDoc,
    InvoiceReading,
    PurchaseOrder,
    Records,
)
from bap.db.store import Database, Event
from bap.erp_client import ErpClient
from bap.risk.decide import decide
from bap.workflow.documents import Documents
from bap.workflow.models import Decided, InvoiceInput, Matched, Note
from bap.workflow.posting import build_request, not_booked, values_of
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


def named_orders(doc: InvoiceDoc) -> list[str]:
    """The order numbers the invoice states, as written."""
    fields = [*doc.order_references, *(line.order_reference for line in doc.lines)]
    return list(dict.fromkeys(f.value.strip() for f in fields if f.value and f.value.strip()))


async def load_records(
    erp: ErpClient, supplier_id: str | None, named: Sequence[str] = ()
) -> Records:
    """All suppliers; the books of one of them; and the orders the invoice names, whosever they
    are, so that an order of another supplier is seen as that.
    """
    buyer = await erp.buyer()
    suppliers = await erp.suppliers()
    orders: dict[str, PurchaseOrder] = {}
    catalogue, invoices = (), ()
    if any(s.supplier_id == supplier_id for s in suppliers):
        assert supplier_id is not None
        orders = {order.number: order for order in await erp.orders(supplier_id)}
        catalogue = await erp.catalogue(supplier_id)
        invoices = await erp.invoices(supplier_id)
    for number in named:
        if number not in orders and (order := await erp.order(number)) is not None:
            orders[order.number] = order
    return Records(
        buyer=buyer,
        suppliers=suppliers,
        catalogue=catalogue,
        orders=tuple(orders.values()),
        receipts=tuple([r for number in orders for r in await erp.receipts(number)]),
        invoices=invoices,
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
        source = reading.xml or reading.page
        assert source is not None
        async with ErpClient(self.erp_url) as erp:
            suppliers = await erp.suppliers()
            supplier_id = await self.steps.identify_supplier(document, reading, suppliers)
            records = await load_records(erp, supplier_id, named_orders(source))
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
        values = values_of(source, supplier_id)
        left_out: tuple[str, ...] = ()
        if not values.missing():
            try:
                left_out = not_booked(source, build_request(values, source, link, records))
            except ValueError as error:  # the invoice still goes to a person
                left_out = (f"no posting could be built: {error}",)
        await self.probe(Point.MATCH_AFTER)
        return Matched(values=values, checks=checks, link=link, not_booked=left_out)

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
