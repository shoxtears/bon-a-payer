"""Reads and writes of our database. Each method is one transaction."""

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import date

from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from pydantic import JsonValue

from bap.contracts import (
    POSTING_TRANSITIONS,
    Mode,
    Model,
    PostingRecord,
    PostingRequest,
    PostingState,
)

SYSTEM = "system"


class IllegalTransition(Exception):
    """A state change that ``POSTING_TRANSITIONS`` does not allow."""


class Posting(PostingRecord):
    run_id: str
    attempt: int
    settle_day: date | None
    age: float | None
    """Seconds since the last dispatch, by the database clock."""


class Settings(Model):
    mode: Mode
    kill_switch: bool


class Event(Model):
    workflow_id: str
    step: str | None
    actor: str
    action: str
    data: dict[str, JsonValue]


_SELECT = """
SELECT request, payload_hash, state, workflow_id, run_id, attempt, updated_at, erp_entry_id,
       detail, settle_day, EXTRACT(EPOCH FROM now() - dispatched_at)::float8 AS age
FROM postings WHERE business_key = %s
"""

# The settings row is locked, so that no dispatch commits after a change of the kill switch or
# the mode has committed.
_TRANSITION = """
WITH current AS (SELECT mode, kill_switch FROM settings FOR SHARE)
UPDATE postings AS p SET
    state = %(target)s,
    attempt = p.attempt + CASE WHEN %(target)s = 'ready' THEN 1 ELSE 0 END,
    detail = %(detail)s,
    erp_entry_id = coalesce(%(entry)s, p.erp_entry_id),
    dispatched_at = CASE WHEN %(target)s = 'dispatched' THEN now() ELSE p.dispatched_at END,
    settle_day = CASE WHEN %(target)s = 'dispatched' THEN NULL
                      ELSE coalesce(%(day)s, p.settle_day) END,
    updated_at = now()
FROM current
WHERE p.business_key = %(key)s AND p.state = %(source)s AND p.attempt = %(attempt)s
  -- A refused posting is reopened only by the workflow that owns it.
  AND (%(source)s <> 'rejected'
       OR (p.workflow_id = %(workflow)s AND p.run_id = %(run)s))
  AND (%(target)s <> 'dispatched'
       OR (NOT current.kill_switch
           AND (current.mode = 'automatic'
                OR (current.mode = 'assisted' AND %(person)s))))
RETURNING p.business_key
"""


class Database:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[AsyncConnection[DictRow]]:
        async with await AsyncConnection[DictRow].connect(
            self.dsn, row_factory=dict_row
        ) as connection:
            yield connection

    # --- settings -----------------------------------------------------------------------------

    async def settings(self) -> Settings:
        async with self._transaction() as connection:
            cursor = await connection.execute("SELECT mode, kill_switch FROM settings")
            return Settings.model_validate(await cursor.fetchone())

    async def set_mode(self, mode: Mode, actor: str) -> None:
        async with self._transaction() as connection:
            old = await _locked_settings(connection)
            await connection.execute("UPDATE settings SET mode = %s", (mode,))
            await _insert_event(
                connection, _settings_event(actor, "mode changed", old.mode.value, mode.value)
            )

    async def set_kill_switch(self, on: bool, actor: str) -> None:
        async with self._transaction() as connection:
            old = await _locked_settings(connection)
            await connection.execute("UPDATE settings SET kill_switch = %s", (on,))
            await _insert_event(
                connection, _settings_event(actor, "kill switch changed", old.kill_switch, on)
            )

    # --- audit trail --------------------------------------------------------------------------

    async def record(self, event: Event) -> None:
        async with self._transaction() as connection:
            await _insert_event(connection, event)

    async def events(self, workflow_id: str) -> list[Event]:
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "SELECT workflow_id, step, actor, action, data FROM events"
                " WHERE workflow_id = %s ORDER BY id",
                (workflow_id,),
            )
            return [Event.model_validate(row) for row in await cursor.fetchall()]

    # --- postings -----------------------------------------------------------------------------

    async def posting(self, business_key: str) -> Posting | None:
        async with self._transaction() as connection:
            return await _posting(connection, business_key)

    async def requests_of_supplier(self, supplier_id: str, except_key: str) -> list[PostingRequest]:
        """What we have posted or may still post for this supplier."""
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "SELECT request FROM postings WHERE request->>'supplier_id' = %s"
                " AND business_key <> %s"
                " AND state IN ('ready', 'dispatched', 'unresolved', 'confirmed')"
                " ORDER BY created_at, business_key",
                (supplier_id, except_key),
            )
            return [PostingRequest.model_validate(r["request"]) for r in await cursor.fetchall()]

    async def prepare(
        self, request: PostingRequest, payload_hash: str, workflow_id: str, run_id: str
    ) -> Posting:
        """Create the READY row, or refresh our own READY row with what will now be sent.

        The row returned may belong to another workflow. It is then left as it is.
        """
        values: Mapping[str, object] = {
            "key": request.business_key,
            "reference": request.reference,
            "hash": payload_hash,
            "request": Jsonb(request.model_dump(mode="json")),
            "workflow": workflow_id,
            "run": run_id,
        }
        async with self._transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO postings
                    (business_key, state, reference, payload_hash, request, workflow_id, run_id)
                VALUES (%(key)s, 'ready', %(reference)s, %(hash)s, %(request)s,
                        %(workflow)s, %(run)s)
                ON CONFLICT DO NOTHING
                """,
                values,
            )
            created = cursor.rowcount == 1
            if not created:
                await connection.execute(
                    "UPDATE postings SET payload_hash = %(hash)s, request = %(request)s,"
                    " updated_at = now() WHERE business_key = %(key)s AND state = 'ready'"
                    " AND workflow_id = %(workflow)s AND run_id = %(run)s",
                    values,
                )
            posting = await _posting(connection, request.business_key)
            if posting is None:
                raise IllegalTransition(f"reference {request.reference} belongs to another key")
            if created:
                await _insert_event(
                    connection,
                    _posting_event(posting, SYSTEM, "posting created"),
                )
            return posting

    async def transition(
        self,
        business_key: str,
        source: PostingState,
        target: PostingState,
        *,
        attempt: int,
        actor: str = SYSTEM,
        detail: str = "",
        erp_entry_id: str | None = None,
        settle_day: date | None = None,
        person_approved: bool = False,
        owner: tuple[str, str] | None = None,
    ) -> Posting | None:
        """The only way a posting changes state. None means that this call changed nothing.

        A move to DISPATCHED also needs the kill switch off and a mode that allows the send.
        A move out of REJECTED needs a person as actor, and ``owner``, the workflow and run that
        the row must belong to.
        """
        if target not in POSTING_TRANSITIONS[source]:
            raise IllegalTransition(f"{source} -> {target}")
        if source is PostingState.REJECTED and (actor == SYSTEM or owner is None):
            raise IllegalTransition("only a person reopens a refused posting, for its own workflow")
        workflow_id, run_id = owner or (None, None)
        async with self._transaction() as connection:
            cursor = await connection.execute(
                _TRANSITION,
                {
                    "key": business_key,
                    "source": source,
                    "target": target,
                    "attempt": attempt,
                    "detail": detail,
                    "entry": erp_entry_id,
                    "day": settle_day,
                    "person": person_approved,
                    "workflow": workflow_id,
                    "run": run_id,
                },
            )
            if await cursor.fetchone() is None:
                return None
            posting = await _posting(connection, business_key)
            assert posting is not None
            await _insert_event(connection, _posting_event(posting, actor, f"{source} -> {target}"))
            return posting

    async def withdraw(self, business_key: str, attempt: int) -> None:
        """Make a dispatch of this attempt impossible, if it has not happened yet."""
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "UPDATE postings SET attempt = attempt + 1, updated_at = now()"
                " WHERE business_key = %s AND state = 'ready' AND attempt = %s",
                (business_key, attempt),
            )
            if cursor.rowcount:
                posting = await _posting(connection, business_key)
                assert posting is not None
                await _insert_event(
                    connection, _posting_event(posting, SYSTEM, "attempt withdrawn, not sent")
                )

    async def set_settle_day(self, business_key: str, day: date) -> None:
        async with self._transaction() as connection:
            await connection.execute(
                "UPDATE postings SET settle_day = %s WHERE business_key = %s"
                " AND state = 'unresolved' AND settle_day IS NULL",
                (day, business_key),
            )


async def _locked_settings(connection: AsyncConnection[DictRow]) -> Settings:
    cursor = await connection.execute("SELECT mode, kill_switch FROM settings FOR UPDATE")
    return Settings.model_validate(await cursor.fetchone())


def _settings_event(actor: str, action: str, old: JsonValue, new: JsonValue) -> Event:
    return Event(
        workflow_id="settings", step=None, actor=actor, action=action, data={"old": old, "new": new}
    )


async def _posting(connection: AsyncConnection[DictRow], business_key: str) -> Posting | None:
    cursor = await connection.execute(_SELECT, (business_key,))
    row = await cursor.fetchone()
    return None if row is None else Posting.model_validate(row)


def _posting_event(posting: Posting, actor: str, action: str) -> Event:
    return Event(
        workflow_id=posting.workflow_id,
        # No step: the state check already makes the change happen once.
        step=None,
        actor=actor,
        action=action,
        data={
            "business_key": posting.request.business_key,
            "reference": posting.request.reference,
            "attempt": posting.attempt,
            "payload_hash": posting.payload_hash,
            "erp_entry_id": posting.erp_entry_id,
            "detail": posting.detail,
        },
    )


async def _insert_event(connection: AsyncConnection[DictRow], event: Event) -> None:
    await connection.execute(
        "INSERT INTO events (workflow_id, step, actor, action, data)"
        " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (workflow_id, step) DO NOTHING",
        (event.workflow_id, event.step, event.actor, event.action, Jsonb(event.data)),
    )
