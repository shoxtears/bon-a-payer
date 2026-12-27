"""A worker killed in the middle of a posting, on request.

The request is a row of ``demo_crash``. The worker's probe stops it right after the booking
left, the supervisor kills the process there, and the probe of the next process writes what the
search of the ERP found. States: armed, sent, lost, back, found.
"""

import asyncio
from collections.abc import Mapping

from psycopg import AsyncConnection
from temporalio import activity

from bap.db import DEFAULT_DSN
from bap.db.store import Database, Event
from bap.erp_client import DEFAULT_URL, ErpClient
from bap.workflow.posting import reference_for
from bap.workflow.probes import Point, Probe

ACTOR = "demo"


async def prepare(dsn: str) -> None:
    async with await AsyncConnection.connect(dsn) as connection:
        await connection.execute(
            "CREATE TABLE IF NOT EXISTS demo_crash"
            " (document text PRIMARY KEY, state text NOT NULL DEFAULT 'armed')"
        )


async def arm(dsn: str, document: str) -> None:
    async with await AsyncConnection.connect(dsn) as connection:
        await connection.execute(
            "INSERT INTO demo_crash (document) VALUES (%s) ON CONFLICT DO NOTHING", (document,)
        )


async def advance(dsn: str, source: str, target: str, document: str | None = None) -> str | None:
    """Move one request on, and say which. None when there is none."""
    async with await AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "UPDATE demo_crash SET state = %(target)s WHERE document = ("
            " SELECT document FROM demo_crash WHERE state = %(source)s"
            " AND (%(document)s::text IS NULL OR document = %(document)s) LIMIT 1)"
            " AND state = %(source)s RETURNING document",
            {"source": source, "target": target, "document": document},
        )
        row = await cursor.fetchone()
    return None if row is None else str(row[0])


async def note(database: Database, document: str, action: str, **data: str) -> None:
    await database.record(
        Event(
            workflow_id=document,
            step=f"demo:{action}",
            actor=ACTOR,
            action=action,
            data=dict(data),
        )
    )


async def _search(database: Database, erp_url: str, document: str) -> None:
    async with await AsyncConnection.connect(database.dsn) as connection:
        cursor = await connection.execute(
            "SELECT business_key FROM postings WHERE workflow_id = %s", (document,)
        )
        row = await cursor.fetchone()
    assert row is not None
    reference = reference_for(str(row[0]))
    await note(database, document, "searching the ERP", reference=reference)
    async with ErpClient(erp_url) as erp:
        entries = await erp.search(reference)
    if len(entries) == 1 and await advance(database.dsn, "back", "found", document):
        await note(database, document, "found once in the ERP", entry=entries[0].entry_id)


def probe_for(env: Mapping[str, str]) -> Probe:
    database = Database(env.get("BAP_DATABASE_URL", DEFAULT_DSN))
    erp_url = env.get("BAP_ERP_URL", DEFAULT_URL)

    async def probe(point: str) -> None:
        if point not in (Point.AFTER_SEND, Point.RECONCILE_BEFORE):
            return
        document = str(activity.info().workflow_id)
        if point == Point.AFTER_SEND:
            if await advance(database.dsn, "armed", "sent", document):
                # The supervisor kills the process here. Without one, go on after a while.
                await asyncio.sleep(30)
            return
        async with await AsyncConnection.connect(database.dsn) as connection:
            cursor = await connection.execute(
                "SELECT 1 FROM demo_crash WHERE document = %s AND state = 'back'", (document,)
            )
            back = await cursor.fetchone() is not None
        if back:
            await _search(database, erp_url, document)

    return probe
