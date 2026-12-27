"""``python -m bap.demo.supervisor``: the worker as a child that can be killed and comes back."""

import asyncio
import contextlib
import logging
import os
import signal
import sys

import psycopg

from bap.db import DEFAULT_DSN
from bap.db.store import Database
from bap.demo import crash

AWAY = 5.0
"""Seconds before a killed worker is started again."""
POLL = 0.2
log = logging.getLogger(__name__)


async def _start() -> asyncio.subprocess.Process:
    child = await asyncio.create_subprocess_exec(sys.executable, "-m", "bap.workflow.worker")
    log.info("worker started, process %s", child.pid)
    return child


async def supervise(database: Database, stop: asyncio.Event) -> None:
    child = await _start()
    try:
        while not stop.is_set():
            document = None
            # The table is made by the API, and the database can be away for a moment.
            with contextlib.suppress(psycopg.Error):
                document = await crash.advance(database.dsn, "sent", "lost")
            if document is not None:
                child.kill()
                await child.wait()
                log.info("killed worker %s with SIGKILL", child.pid)
                await crash.note(database, document, "worker lost", signal="SIGKILL")
                await asyncio.sleep(AWAY)
                await crash.advance(database.dsn, "lost", "back", document)
                await crash.note(database, document, "worker back")
                child = await _start()
            elif child.returncode is not None:
                log.warning("the worker ended with %s", child.returncode)
                await asyncio.sleep(1)
                child = await _start()
            await asyncio.sleep(POLL)
    finally:
        if child.returncode is None:
            child.terminate()
            await child.wait()


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = asyncio.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(name, stop.set)
    await supervise(Database(os.environ.get("BAP_DATABASE_URL", DEFAULT_DSN)), stop)


if __name__ == "__main__":
    asyncio.run(main())
