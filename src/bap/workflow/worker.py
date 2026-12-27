"""``python -m bap.workflow.worker``."""

import asyncio
import os
from pathlib import Path

from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Worker

from bap.db import DEFAULT_DSN
from bap.db.store import Database
from bap.erp_client import DEFAULT_URL
from bap.workflow.activities import Heartbeats, ReadingActivities
from bap.workflow.documents import Documents
from bap.workflow.posting_activities import PostingActivities, Timing
from bap.workflow.steps import RecordedSteps
from bap.workflow.workflow import InvoiceWorkflow

TASK_QUEUE = "bap-invoices"


async def connect(address: str, identity: str | None = None) -> Client:
    return await Client.connect(address, data_converter=pydantic_data_converter, identity=identity)


def make_worker(
    client: Client, task_queue: str, reading: ReadingActivities, posting: PostingActivities
) -> Worker:
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[InvoiceWorkflow],
        activities=[
            reading.receive,
            reading.parse,
            reading.extract,
            reading.verify,
            reading.match,
            reading.decide,
            reading.record,
            posting.adopt,
            posting.prepare,
            posting.dispatch,
            posting.close_attempt,
            posting.reconcile,
            posting.resolve_from_ledger,
        ],
        interceptors=[Heartbeats()],
    )


async def main() -> None:
    env = os.environ.get
    database = Database(env("BAP_DATABASE_URL", DEFAULT_DSN))
    erp_url = env("BAP_ERP_URL", DEFAULT_URL)
    delay = float(env("BAP_ERP_COMMIT_DELAY", "30"))
    # The real reading and judging steps replace this.
    steps = RecordedSteps(Path(env("BAP_RECORDED_STEPS", "var/recorded")))
    reading = ReadingActivities(
        database,
        steps,
        Documents(Path(env("BAP_DOCUMENTS", "var/documents"))),
        erp_url,
    )
    posting = PostingActivities(database, steps, erp_url, Timing(commit_delay=delay))
    client = await connect(env("BAP_TEMPORAL", "127.0.0.1:7233"))
    await make_worker(client, TASK_QUEUE, reading, posting).run()


if __name__ == "__main__":
    asyncio.run(main())
