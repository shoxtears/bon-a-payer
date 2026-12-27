"""The worker of the upgrade demo: the real workflow with recorded reading, so no model is asked.

``python -m ops.upgrade.worker <recorded> <documents> <database dsn> <erp url> <task queue>
<gates>``. Which version it is, the first folder of ``PYTHONPATH`` decides.

While ``<gates>/hold-<workflow id>`` exists, that invoice stays at the point named in the file:
by default in its dispatch, between the answer of the ERP and our record of it.
"""

import asyncio
import os
import signal
import sys
from pathlib import Path

from temporalio import activity

from bap.db.store import Database
from bap.workflow.documents import Documents
from bap.workflow.posting_activities import PostingActivities, Timing
from bap.workflow.probes import Point, Probe
from bap.workflow.steps import RecordedSteps
from bap.workflow.worker import (
    SHUTDOWN_LIMIT,
    Certification,
    Recording,
    connect,
    installed,
    make_worker,
    serve,
)

# Short, so that a lost response is settled in seconds.
TIMING = Timing(commit_delay=1.0, margin=4.5, poll=0.2, http_timeout=1.5, send_deadline=3.0)


class Steps(RecordedSteps):
    """With what ``Recording`` writes beside a decision."""

    software = installed()

    def certification(self) -> Certification:
        return Certification()


def hold_in(gates: Path) -> Probe:
    async def probe(point: str) -> None:
        gate = gates / f"hold-{activity.info().workflow_id}"
        if not gate.exists() or point != (gate.read_text() or Point.AFTER_SEND):
            return
        gate.with_name(f"held-{activity.info().workflow_id}").touch()
        while gate.exists():
            await asyncio.sleep(0.05)

    return probe


async def main(
    recorded: str, documents: str, dsn: str, erp_url: str, task_queue: str, gates: str
) -> None:
    database, steps, store = Database(dsn), Steps(Path(recorded)), Documents(Path(documents))
    probe = hold_in(Path(gates))
    # Recording asks its steps only for ``software`` and ``certification()``.
    reading = Recording(database, steps, store, erp_url, probe)  # pyright: ignore[reportArgumentType]
    posting = PostingActivities(database, steps, erp_url, TIMING, probe)
    client = await connect(
        os.environ.get("BAP_TEMPORAL", "127.0.0.1:7233"), identity=os.environ["BAP_IDENTITY"]
    )
    versioned = os.environ.get("BAP_WORKER_VERSIONING") == "1"
    worker = make_worker(
        client, task_queue, reading, posting, versioned=versioned, graceful=SHUTDOWN_LIMIT
    )
    watch = asyncio.create_task(die_with(os.getppid()))
    await serve(worker)
    watch.cancel()


async def die_with(parent: int) -> None:
    """A worker must not outlive the test that started it."""
    while os.getppid() == parent:
        await asyncio.sleep(0.2)
    os.kill(os.getpid(), signal.SIGKILL)


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
