"""A worker killed in the middle of a posting, on request.

The request is a row of ``demo_crash``, keyed by the workflow id of the invoice. The worker's
probe stops it right after the booking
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
UNDER_WAY = 90
"""Seconds after which a request that did not end as ``found`` no longer counts."""


async def prepare(dsn: str) -> None:
    async with await AsyncConnection.connect(dsn) as connection:
        # Two processes that start at once must not both create it.
        await connection.execute("SELECT pg_advisory_xact_lock(hashtext('bap.demo'))")
        await connection.execute(
            "CREATE TABLE IF NOT EXISTS demo_crash"
            " (workflow_id text PRIMARY KEY, state text NOT NULL DEFAULT 'armed',"
            " armed_at timestamptz NOT NULL DEFAULT now())"
        )


async def under_way(dsn: str) -> bool:
    async with await AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT 1 FROM demo_crash WHERE state <> 'found'"
            " AND armed_at > now() - make_interval(secs => %s)",
            (UNDER_WAY,),
        )
        return await cursor.fetchone() is not None


async def arm(dsn: str, workflow_id: str) -> None:
    async with await AsyncConnection.connect(dsn) as connection:
        await connection.execute(
            "INSERT INTO demo_crash (workflow_id) VALUES (%s) ON CONFLICT DO NOTHING",
            (workflow_id,),
        )


async def advance(dsn: str, source: str, target: str, workflow_id: str | None = None) -> str | None:
    """Move one request on, and say which. None when there is none."""
    async with await AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "UPDATE demo_crash SET state = %(target)s WHERE workflow_id = ("
            " SELECT workflow_id FROM demo_crash WHERE state = %(source)s"
            " AND (%(id)s::text IS NULL OR workflow_id = %(id)s) LIMIT 1)"
            " AND state = %(source)s RETURNING workflow_id",
            {"source": source, "target": target, "id": workflow_id},
        )
        row = await cursor.fetchone()
    return None if row is None else str(row[0])


async def note(database: Database, workflow_id: str, action: str, **data: str) -> None:
    await database.record(
        Event(
            workflow_id=workflow_id,
            step=f"demo:{action}",
            actor=ACTOR,
            action=action,
            data=dict(data),
        )
    )


async def _search(database: Database, erp_url: str, workflow_id: str) -> None:
    async with await AsyncConnection.connect(database.dsn) as connection:
        cursor = await connection.execute(
            "SELECT business_key FROM postings WHERE workflow_id = %s", (workflow_id,)
        )
        row = await cursor.fetchone()
    assert row is not None
    reference = reference_for(str(row[0]))
    await note(database, workflow_id, "searching the ERP", reference=reference)
    async with ErpClient(erp_url) as erp:
        entries = await erp.search(reference)
    if len(entries) == 1 and await advance(database.dsn, "back", "found", workflow_id):
        await note(database, workflow_id, "found once in the ERP", entry=entries[0].entry_id)


def probe_for(env: Mapping[str, str]) -> Probe:
    database = Database(env.get("BAP_DATABASE_URL", DEFAULT_DSN))
    erp_url = env.get("BAP_ERP_URL", DEFAULT_URL)

    async def probe(point: str) -> None:
        if point not in (Point.AFTER_SEND, Point.RECONCILE_BEFORE):
            return
        workflow_id = str(activity.info().workflow_id)
        if point == Point.AFTER_SEND:
            if await advance(database.dsn, "armed", "sent", workflow_id):
                # The supervisor kills the process here. Without one, go on after a while.
                await asyncio.sleep(30)
            return
        async with await AsyncConnection.connect(database.dsn) as connection:
            cursor = await connection.execute(
                "SELECT 1 FROM demo_crash WHERE workflow_id = %s AND state = 'back'",
                (workflow_id,),
            )
            back = await cursor.fetchone() is not None
        if back:
            await _search(database, erp_url, workflow_id)

    return probe
