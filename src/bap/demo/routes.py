"""The two buttons of the demo. Mounted only when ``BAP_DEMO=1``."""

import asyncio
import contextlib
import logging

import httpx
from fastapi import APIRouter, HTTPException
from temporalio.service import RPCError

from bap.contracts import Mode, Model
from bap.db.migrate import migrate
from bap.demo import crash, database, files, seed
from bap.workflow import worker
from services.api import intake, models, views
from services.api.app import User
from services.api.context import Context

FAULT_DELAY = 12.0
"""Seconds after which the ERP books the request it did not answer: inside its documented
delay, which the demo sets to 15."""
log = logging.getLogger(__name__)


class Crashing(Model):
    id: str
    reference: str
    """Under which the ledger will hold exactly one entry."""


class Demo:
    def __init__(self, context: Context) -> None:
        self.context = context
        self._lock = asyncio.Lock()
        self._seeding: asyncio.Task[None] | None = None

    async def _fresh(self) -> files.DemoInvoice:
        for invoice in files.manifest().invoices:
            if invoice.group is not files.Group.SPARE:
                continue
            document = self.context.documents.put(files.content(invoice))
            dsn = self.context.database.dsn
            if await views.summary(dsn, self.context.prefix, document) is None:
                return invoice
        raise HTTPException(409, "no fresh invoice is left: reset the demo")

    async def _refuse_while_busy(self) -> None:
        """A reset and a crash never run beside each other, or beside one of their own."""
        if self._seeding is not None and not self._seeding.done():
            raise HTTPException(409, "the demo is being reset: wait until it is done")
        if await crash.under_way(self.context.database.dsn):
            raise HTTPException(409, "a crash during a posting is still under way: wait for it")

    def _refuse_while_locked(self) -> None:
        """Checked and taken with no ``await`` between, so that only one request gets the lock."""
        if self._lock.locked():
            raise HTTPException(409, "the demo is busy with a reset or a crash: try again")

    async def crash_during_posting(self, user: User) -> Crashing:
        """Send a fresh invoice, have the ERP book it late, and kill the worker once the
        booking has left. Its audit trail then shows the recovery.
        """
        self._refuse_while_locked()
        async with self._lock:
            await self._refuse_while_busy()
            return await self._crash(user)

    async def _crash(self, user: User) -> Crashing:
        settings = await self.context.database.settings()
        alpha = await worker.dial_alpha(self.context.database.dsn)
        stops = worker.certification(self.context.calibration, worker.installed()).certificates
        certified = any(c.stop.alpha == alpha and c.threshold is not None for c in stops)
        if settings.mode is not Mode.AUTOMATIC or settings.kill_switch or not certified:
            raise HTTPException(
                409, "set the mode to automatic, the kill switch off and a certified stop first"
            )
        invoice = await self._fresh()
        assert invoice.reference is not None
        fault = {"reference": invoice.reference, "kind": "late_commit", "delay": FAULT_DELAY}
        async with httpx.AsyncClient(base_url=self.context.erp_url, trust_env=False) as erp:
            (await erp.post("/admin/faults", json=fault)).raise_for_status()
        content = files.content(invoice)
        document = self.context.documents.put(content)
        await crash.arm(self.context.database.dsn, self.context.workflow_id(document))
        await intake.receive(self.context, content, invoice.file, invoice.received_on, user)
        return Crashing(id=document, reference=invoice.reference)

    async def reset(self, user: User) -> None:
        """A new schema, empty ERP books, and the invoices sent again."""
        self._refuse_while_locked()
        async with self._lock:
            await self._refuse_while_busy()
            dsn = self.context.database.dsn
            for row in await views.summaries(dsn, self.context.prefix, models.View.ALL, None, 1000):
                if await intake.workflow_status(self.context, row.document) is not None:
                    workflow_id = self.context.workflow_id(row.document)
                    handle = self.context.temporal.get_workflow_handle(workflow_id)
                    with contextlib.suppress(RPCError):  # it has finished
                        await handle.terminate("the demo was reset")
            await database.empty_schema(dsn)
            await migrate(dsn)
            await crash.prepare(dsn)
            async with httpx.AsyncClient(base_url=self.context.erp_url, trust_env=False) as erp:
                (await erp.post("/admin/reset")).raise_for_status()
            log.info("the demo was reset by %s", user)
            self._seeding = asyncio.create_task(self._seed())

    async def _seed(self) -> None:
        try:
            await seed.seed(self.context)
        except Exception:
            log.exception("seeding failed")


def router(context: Context) -> APIRouter:
    demo = Demo(context)
    routes = APIRouter(prefix="/api/demo", tags=["demo"])
    refused: dict[int | str, dict[str, object]] = {409: {"model": models.Problem}}
    routes.post("/crash-during-posting", operation_id="crashDuringPosting", responses=refused)(
        demo.crash_during_posting
    )
    routes.post("/reset", operation_id="resetDemo", status_code=202, responses=refused)(demo.reset)
    return routes
