"""``python -m bap.demo.seed``: load the books into the ERP and send the invoices."""

import asyncio
import contextlib
import os
import sys
from collections import Counter
from pathlib import Path

import httpx
from temporalio.service import RPCError

from bap.db.migrate import migrate
from bap.demo import crash, database, files
from bap.erp_client import world_to_erp
from bap.workflow import worker
from services.api import intake, models, views
from services.api.context import Context, from_env

ACTOR = "demo"
SETTLED = (
    models.Phase.POSTED,
    models.Phase.HELD,
    models.Phase.AWAITING_REVIEW,
    models.Phase.DISCREPANT,
)


async def empty(context: Context, why: str) -> None:
    """A new schema and empty ERP books, with no workflow of the old ones left running."""
    if not context.demo:
        raise ValueError("refusing to empty a system that is not the demo")
    dsn = context.database.dsn
    await database.check_may_be_emptied(dsn)  # before any workflow is ended
    for row in await views.summaries(dsn, context.prefix, models.View.ALL, None, 1000):
        if await intake.workflow_status(context, row.document) is not None:
            handle = context.temporal.get_workflow_handle(context.workflow_id(row.document))
            with contextlib.suppress(RPCError):  # it has finished
                await handle.terminate(why)
    await database.empty_schema(dsn)
    await migrate(dsn)
    await crash.prepare(dsn)
    async with httpx.AsyncClient(base_url=context.erp_url, trust_env=False) as erp:
        (await erp.post("/admin/reset")).raise_for_status()


async def _set_up(context: Context, folder: Path) -> None:
    async with httpx.AsyncClient(base_url=context.erp_url, trust_env=False, timeout=30) as erp:
        for world in files.worlds(folder):
            (await erp.post("/admin/load", json=world_to_erp(world))).raise_for_status()
    await context.database.set_mode(models.Mode.AUTOMATIC, ACTOR)
    certification = worker.certification(context.calibration, worker.installed())
    certified = [c for c in certification.certificates if c.threshold is not None]
    if certified:  # the strictest stop that has a threshold
        await worker.set_dial(context.database, certified[0].stop.alpha, ACTOR)


async def _send(context: Context, invoice: files.DemoInvoice, folder: Path) -> str:
    content = files.content(invoice, folder)
    received = await intake.receive(context, content, invoice.file, invoice.received_on, ACTOR)
    return received.id


async def settled(context: Context, documents: list[str], seconds: float = 900) -> list[views.Row]:
    """Wait until each of them is posted, held or with a person.

    Long, because the scans are read by OCR one at a time, which takes minutes on a busy machine.
    """
    async with asyncio.timeout(seconds):
        while True:
            dsn, prefix = context.database.dsn, context.prefix
            rows = [await views.summary(dsn, prefix, d) for d in documents]
            found = [row for row in rows if row is not None and row.phase in SETTLED]
            if len(found) == len(documents):
                return found
            await asyncio.sleep(0.5)


async def seed(context: Context, folder: Path = files.FIXTURES) -> list[str]:
    """The ids of the invoices sent. Nothing happens when the demo already holds invoices."""
    dsn = context.database.dsn
    held = await views.summaries(dsn, context.prefix, models.View.ALL, None, 1000)
    if held:
        # The database can outlive the volume with the files and the ERP books.
        if any((context.documents.directory / row.document).exists() for row in held):
            return []
        await empty(context, "the demo's volume is new")
    await _set_up(context, folder)
    invoices = files.manifest(folder).invoices
    later = (files.Group.REPEATED, files.Group.SPARE)
    sent = [await _send(context, i, folder) for i in invoices if i.group not in later]
    repeated = [i for i in invoices if i.group is files.Group.REPEATED]
    if repeated:
        # A copy is only a copy once the first one is in the books.
        await settled(context, sent)
        sent += [await _send(context, i, folder) for i in repeated]
    return sent


async def main() -> None:
    if os.environ.get("BAP_DEMO") != "1":
        sys.exit("BAP_DEMO is not 1: the seed is for the demo only")
    context = await from_env(os.environ)
    folder = Path(os.environ.get("BAP_DEMO_FIXTURES", str(files.FIXTURES)))
    sent = await seed(context, folder)
    if not sent:
        print("the demo already holds invoices; POST /api/demo/reset starts over")
        return
    rows = await settled(context, sent)
    counts = Counter(row.phase.value for row in rows)
    print(f"{len(rows)} invoices sent: " + ", ".join(f"{n} {p}" for p, n in sorted(counts.items())))


if __name__ == "__main__":
    asyncio.run(main())
