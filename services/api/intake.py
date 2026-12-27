"""A file arrives: it is stored and its workflow is started, once."""

from datetime import date

from psycopg import AsyncConnection
from temporalio.client import WorkflowExecutionStatus
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.service import RPCError, RPCStatusCode

from bap.db.store import Event
from bap.workflow.models import InvoiceInput
from bap.workflow.workflow import InvoiceWorkflow
from services.api.context import Context
from services.api.models import Received

_ALIVE = (WorkflowExecutionStatus.RUNNING, WorkflowExecutionStatus.COMPLETED)


async def workflow_status(context: Context, document: str) -> WorkflowExecutionStatus | None:
    try:
        handle = context.temporal.get_workflow_handle(context.workflow_id(document))
        description = await handle.describe()
    except RPCError as error:
        if error.status is RPCStatusCode.NOT_FOUND:
            return None
        raise
    return description.status


async def receive(
    context: Context, content: bytes, file_name: str, received_on: date, actor: str
) -> Received:
    """The same file again returns the running or finished workflow of the first time. A file
    whose workflow was cancelled or failed starts over.
    """
    document = context.documents.put(content)
    async with await AsyncConnection.connect(context.database.dsn) as connection:
        cursor = await connection.execute(
            "INSERT INTO invoices (document, file_name, received_on) VALUES (%s, %s, %s)"
            " ON CONFLICT (document) DO NOTHING",
            (document, file_name.replace("\x00", "")[:200], received_on),
        )
        new = cursor.rowcount == 1
    if not new and await workflow_status(context, document) in _ALIVE:
        return Received(id=document, new=False)
    try:
        await context.temporal.start_workflow(
            InvoiceWorkflow.run,
            InvoiceInput(document=document, received_on=received_on),
            id=context.workflow_id(document),
            task_queue=context.task_queue,
            # The demo's books are emptied while Temporal keeps running: a workflow of a file
            # that they have never seen is a left over, and would not move again.
            id_conflict_policy=WorkflowIDConflictPolicy.TERMINATE_EXISTING
            if new and context.demo
            else WorkflowIDConflictPolicy.USE_EXISTING,
        )
    except RPCError:
        if new:
            async with await AsyncConnection.connect(context.database.dsn) as connection:
                await connection.execute("DELETE FROM invoices WHERE document = %s", (document,))
        raise
    await context.database.record(
        Event(
            workflow_id=context.workflow_id(document),
            step=None,
            actor=actor,
            action="uploaded",
            data={},
        )
    )
    return Received(id=document, new=new)
