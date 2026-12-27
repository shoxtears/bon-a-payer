"""The real worker of the workflow, with the probe of the matrix in its activities.

``python -m chaos.worker <lane directory> <database dsn> <erp url> <task queue>``
"""

import asyncio
import sys
from pathlib import Path

from bap.db.store import Database
from bap.workflow.activities import ReadingActivities
from bap.workflow.documents import Documents
from bap.workflow.posting_activities import PostingActivities
from bap.workflow.worker import connect, make_worker
from chaos.probe import probe_of, watch_parent
from chaos.settings import TEMPORAL, TIMING
from chaos.steps import ChaosSteps


async def main(directory: Path, dsn: str, erp_url: str, task_queue: str) -> None:
    database = Database(dsn)
    probe = probe_of(directory)
    steps = ChaosSteps(directory / "recorded", probe)
    reading = ReadingActivities(
        database,
        steps,
        Documents(directory / "documents"),
        erp_url,
        probe,
    )
    posting = PostingActivities(database, steps, erp_url, TIMING, probe)
    client = await connect(TEMPORAL, identity="bap-chaos")
    watch = asyncio.create_task(watch_parent())
    await make_worker(client, task_queue, reading, posting).run()
    watch.cancel()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), *sys.argv[2:]))
