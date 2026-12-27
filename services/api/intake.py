"""A file arrives: it is stored and its workflow is started, once.

The sweeper repairs what a stopped process left: a row whose workflow was never started, and a
reservation whose workflow has ended. It never sends anything to the ERP.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import date

from psycopg import AsyncConnection
from temporalio.client import WorkflowExecutionStatus
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.service import RPCError, RPCStatusCode

from bap.contracts import PostingState
from bap.db.store import Event
from bap.workflow.models import InvoiceInput
from bap.workflow.workflow import InvoiceWorkflow
from services.api import views
from services.api.context import Context
from services.api.models import Received

_ALIVE = (WorkflowExecutionStatus.RUNNING, WorkflowExecutionStatus.COMPLETED)
STORED = "intake:stored"
"""Probe point: the row is written and the workflow is not started yet."""
ASKED = "sweep:asked"
"""Probe point: Temporal has said that no workflow runs, and the row is not written yet."""
SWEEP_EVERY = 30.0
"""Seconds."""
log = logging.getLogger(__name__)


async def workflow_status(context: Context, document: str) -> WorkflowExecutionStatus | None:
    return await workflow_status_of(context, context.workflow_id(document))


async def workflow_status_of(context: Context, workflow_id: str) -> WorkflowExecutionStatus | None:
    """Of the latest run. None when Temporal knows no such workflow."""
    try:
        description = await context.temporal.get_workflow_handle(workflow_id).describe()
    except RPCError as error:
        if error.status is RPCStatusCode.NOT_FOUND:
            return None
        raise
    return description.status


@asynccontextmanager
async def _alone(context: Context, document: str) -> AsyncGenerator[AsyncConnection]:
    """One upload or sweeper at a time for a file, across processes. Without it a second start
    can follow a workflow that has just completed. The lock ends with the connection.
    """
    async with await AsyncConnection.connect(context.database.dsn, autocommit=True) as connection:
        await connection.execute(
            "SELECT pg_advisory_lock(hashtextextended(%s, 0))", (context.workflow_id(document),)
        )
        yield connection


async def _start(
    context: Context,
    document: str,
    received_on: date,
    conflict: WorkflowIDConflictPolicy = WorkflowIDConflictPolicy.USE_EXISTING,
) -> None:
    await context.temporal.start_workflow(
        InvoiceWorkflow.run,
        InvoiceInput(document=document, received_on=received_on),
        id=context.workflow_id(document),
        task_queue=context.task_queue,
        id_conflict_policy=conflict,
    )


async def _record(context: Context, document: str, actor: str, action: str) -> None:
    await context.database.record(
        Event(
            workflow_id=context.workflow_id(document),
            step=None,
            actor=actor,
            action=action,
            data={},
        )
    )


async def receive(
    context: Context, content: bytes, file_name: str, received_on: date, actor: str
) -> Received:
    """The same file again returns the running or finished workflow of the first time. A file
    whose workflow was cancelled or failed starts over. If the start fails, the row stays and
    the sweeper starts it.
    """
    document = await asyncio.to_thread(context.documents.put, content)
    async with _alone(context, document) as connection:
        cursor = await connection.execute(
            "INSERT INTO invoices (document, file_name, received_on) VALUES (%s, %s, %s)"
            " ON CONFLICT (document) DO NOTHING",
            (document, file_name.replace("\x00", "")[:200], received_on),
        )
        new = cursor.rowcount == 1
        await context.probe(STORED)
        if not new and await workflow_status(context, document) in _ALIVE:
            return Received(id=document, new=False)
        # The demo's books are emptied while Temporal keeps running: a workflow of a file
        # that they have never seen is a left over, and would not move again.
        await _start(
            context,
            document,
            received_on,
            WorkflowIDConflictPolicy.TERMINATE_EXISTING
            if new and context.demo
            else WorkflowIDConflictPolicy.USE_EXISTING,
        )
        await _record(context, document, actor, "uploaded")
    return Received(id=document, new=new)


# --- the sweeper ----------------------------------------------------------------------------------


async def sweep(context: Context) -> None:
    """One pass. Every step may run twice, also beside another sweeper."""
    await _start_what_never_started(context)
    await _free_what_nobody_will_send(context)


async def _start_what_never_started(context: Context) -> None:
    # A workflow that ran has left an event, also after Temporal has forgotten it.
    async with await AsyncConnection.connect(context.database.dsn) as connection:
        cursor = await connection.execute(
            "SELECT document, received_on FROM invoices i WHERE NOT EXISTS ("
            " SELECT 1 FROM events WHERE workflow_id = %s || i.document"
            " AND action IN ('received', 'finished'))"
            " AND %s IS DISTINCT FROM (SELECT action FROM events"
            " WHERE workflow_id = %s || i.document AND action IN ('uploaded', %s)"
            " ORDER BY id DESC LIMIT 1) ORDER BY seq",
            (context.prefix, views.STOPPED, context.prefix, views.STOPPED),
        )
        rows: list[tuple[str, date]] = await cursor.fetchall()
    for document, received_on in rows:
        async with _alone(context, document):
            status = await workflow_status(context, document)
            if status is None:
                await _start(context, document, received_on)
                await _record(context, document, "system", "started by the sweeper")
            elif status is not WorkflowExecutionStatus.RUNNING:
                # Temporal forgets the run after a while; this does not.
                await _record(context, document, "system", views.STOPPED)


async def _free_what_nobody_will_send(context: Context) -> None:
    """A READY row whose workflow has ended or is unknown becomes VOID.

    A new run that reserves the row after Temporal was asked raises its attempt, so the change
    below finds nothing. A sweeper that cannot ask Temporal changes nothing.
    """
    for posting in await context.database.ready_postings():
        status = await workflow_status_of(context, posting.workflow_id)
        if status is WorkflowExecutionStatus.RUNNING:
            continue
        await context.probe(ASKED)
        await context.database.transition(
            posting.request.business_key,
            PostingState.READY,
            PostingState.VOID,
            attempt=posting.attempt,
            detail="its workflow ended without sending it",
        )


async def sweep_forever(context: Context) -> None:
    while True:
        try:
            await sweep(context)
        except Exception:
            log.exception("the sweep failed, the next one tries again")
        await asyncio.sleep(SWEEP_EVERY)
