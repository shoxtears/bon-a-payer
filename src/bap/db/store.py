"""Reads and writes of our database. Each method is one transaction."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import date

from psycopg import AsyncConnection, DataError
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


class BadData(Exception):
    """A value the database cannot hold. Trying again cannot help."""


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
    -- A new attempt, so that a late execution of an older one finds nothing.
    attempt = p.attempt + CASE WHEN %(target)s IN ('ready', 'void') THEN 1 ELSE 0 END,
    detail = %(detail)s,
    erp_entry_id = coalesce(%(entry)s, p.erp_entry_id),
    dispatched_at = CASE WHEN %(target)s = 'dispatched' THEN now() ELSE p.dispatched_at END,
    settle_day = CASE WHEN %(target)s = 'dispatched' THEN NULL
                      ELSE coalesce(%(day)s, p.settle_day) END,
    updated_at = now()
FROM current
WHERE p.business_key = %(key)s AND p.state = %(source)s AND p.attempt = %(attempt)s
  AND (%(target)s <> 'dispatched'
       OR (p.payload_hash = %(hash)s AND NOT current.kill_switch
           AND (current.mode = 'automatic'
                OR (current.mode = 'assisted' AND %(person)s))))
RETURNING p.business_key
"""


class Database:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[AsyncConnection[DictRow]]:
        try:
            async with await AsyncConnection[DictRow].connect(
                self.dsn, row_factory=dict_row
            ) as connection:
                yield connection
        except DataError as error:
            raise BadData(str(error)) from error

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

    async def rows_of_workflow(self, workflow_id: str, except_key: str) -> list[Posting]:
        """The other rows of this workflow. Its own id finds them, whatever was read."""
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "SELECT business_key FROM postings WHERE workflow_id = %s AND business_key <> %s"
                " ORDER BY created_at, business_key",
                (workflow_id, except_key),
            )
            keys = [str(row["business_key"]) for row in await cursor.fetchall()]
            found = [await _posting(connection, key) for key in keys]
            return [posting for posting in found if posting is not None]

    async def ready_postings(self) -> list[Posting]:
        """Every reservation that was not sent. The sweeper asks after their workflows."""
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "SELECT business_key FROM postings WHERE state = 'ready'"
                " ORDER BY created_at, business_key"
            )
            keys = [str(row["business_key"]) for row in await cursor.fetchall()]
            found = [await _posting(connection, key) for key in keys]
            return [posting for posting in found if posting is not None]

    async def settled_of_supplier(self, supplier_id: str) -> frozenset[str]:
        """The keys of our rows that the ERP shows as we hold them. They stay so.

        A DISCREPANT row is not one: the ERP shows an entry that differs from our request, and
        may not show the quantities the row holds.
        """
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "SELECT business_key FROM postings WHERE request->>'supplier_id' = %s"
                " AND state = 'confirmed'",
                (supplier_id,),
            )
            return frozenset(str(row["business_key"]) for row in await cursor.fetchall())

    async def remember_rejection(
        self,
        request: PostingRequest,
        payload_hash: str,
        workflow_id: str,
        run_id: str,
        reason: str,
    ) -> None:
        """A VOID row for a key that has none, so that the same invoice asks a person."""
        key = _text(request.business_key)
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "INSERT INTO postings (business_key, state, reference, payload_hash, request,"
                " workflow_id, run_id, detail) VALUES (%s, 'void', %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT DO NOTHING",
                (
                    key,
                    request.reference,
                    payload_hash,
                    Jsonb(_clean(request.model_dump(mode="json"))),
                    workflow_id,
                    run_id,
                    _text(reason),
                ),
            )
            if cursor.rowcount:
                posting = await _posting(connection, key)
                assert posting is not None
                await _insert_event(
                    connection, _posting_event(posting, SYSTEM, "rejection remembered")
                )

    async def revision(self, supplier_id: str) -> int:
        """Read it before the rows of the supplier, and hand it to ``reserve``."""
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "SELECT revision FROM supplier_revisions WHERE supplier_id = %s", (supplier_id,)
            )
            row = await cursor.fetchone()
            return 0 if row is None else int(row["revision"])

    async def requests_of_supplier(
        self, supplier_id: str, except_key: str, workflow_id: str
    ) -> list[PostingRequest]:
        """What we have posted or may still post for this supplier.

        VOID and REJECTED rows hold no goods. A READY row of this workflow under another key
        is this same invoice before a correction, and ``reserve`` retires it.
        """
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "SELECT request FROM postings WHERE request->>'supplier_id' = %s"
                " AND business_key <> %s"
                " AND state IN ('ready', 'dispatched', 'unresolved', 'confirmed', 'discrepant')"
                " AND NOT (state = 'ready' AND workflow_id = %s)"
                " ORDER BY created_at, business_key",
                (supplier_id, except_key, workflow_id),
            )
            return [PostingRequest.model_validate(r["request"]) for r in await cursor.fetchall()]

    async def reserve(
        self,
        request: PostingRequest,
        payload_hash: str,
        workflow_id: str,
        run_id: str,
        *,
        revision: int,
        attempt: int | None,
        person: str | None,
    ) -> Posting | None:
        """Make the READY row that is dispatched next, in one transaction.

        None: the supplier's revision has moved, so the request was built on rows that are no
        longer all. Otherwise the row of the key, which is READY for this run if this call
        wrote it. It creates the row, rewrites our own READY row, or reopens a VOID or REJECTED
        one of this ``attempt`` under the next. ``person`` approved exactly that attempt; only
        then is a REJECTED row reopened, or a row of another run or workflow taken over. The
        other READY rows of this workflow become VOID.

        A workflow never reserves while another row of it may be in the ledger. If one is
        DISPATCHED, UNRESOLVED, CONFIRMED or DISCREPANT under another key, nothing is written and
        that row is returned. The others are made VOID first: a dispatch that marks its row at
        the same time has either done so, and is seen here, or finds no READY row.
        """
        key = request.business_key
        async with self._transaction() as connection:
            await connection.execute(
                "INSERT INTO supplier_revisions (supplier_id) VALUES (%s) ON CONFLICT DO NOTHING",
                (request.supplier_id,),
            )
            cursor = await connection.execute(
                "SELECT revision FROM supplier_revisions WHERE supplier_id = %s FOR UPDATE",
                (request.supplier_id,),
            )
            current = await cursor.fetchone()
            assert current is not None
            if current["revision"] != revision:
                return None
            await _void_ready(connection, workflow_id, f"replaced by {key}", except_key=key)
            cursor = await connection.execute(
                "SELECT business_key FROM postings WHERE workflow_id = %s AND business_key <> %s"
                " AND state IN ('dispatched', 'unresolved', 'confirmed', 'discrepant')"
                " ORDER BY state IN ('confirmed', 'discrepant'), created_at LIMIT 1",
                (workflow_id, key),
            )
            if (other := await cursor.fetchone()) is not None:
                return await _posting(connection, str(other["business_key"]))
            await connection.execute(
                "SELECT 1 FROM postings WHERE business_key = %s FOR UPDATE", (key,)
            )
            before = await _posting(connection, key)
            values: dict[str, object] = {
                "key": key,
                "reference": request.reference,
                "hash": payload_hash,
                "request": Jsonb(request.model_dump(mode="json")),
                "workflow": workflow_id,
                "run": run_id,
            }
            if before is None:
                cursor = await connection.execute(
                    """
                    INSERT INTO postings (business_key, state, reference, payload_hash, request,
                                          workflow_id, run_id)
                    VALUES (%(key)s, 'ready', %(reference)s, %(hash)s, %(request)s,
                            %(workflow)s, %(run)s)
                    ON CONFLICT DO NOTHING
                    """,
                    values,
                )
                action = "posting created"
            else:
                mine = (before.workflow_id, before.run_id) == (workflow_id, run_id)
                allowed = {
                    PostingState.READY: mine
                    or (person is not None and before.workflow_id == workflow_id),
                    PostingState.VOID: mine or person is not None,
                    PostingState.REJECTED: person is not None,
                }.get(before.state, False)
                if not allowed or before.attempt != attempt:
                    return before
                values["attempt"] = before.attempt + (
                    before.state is not PostingState.READY or not mine
                )
                await connection.execute(
                    "UPDATE postings SET state = 'ready', attempt = %(attempt)s,"
                    " payload_hash = %(hash)s, request = %(request)s, workflow_id = %(workflow)s,"
                    " run_id = %(run)s, detail = '', updated_at = now()"
                    " WHERE business_key = %(key)s",
                    values,
                )
                if before.state is not PostingState.READY:
                    action = f"{before.state} -> ready"
                else:
                    action = "" if mine else "posting taken over"
            posting = await _posting(connection, key)
            if posting is None:
                raise IllegalTransition(f"reference {request.reference} belongs to another key")
            if action:
                await _insert_event(connection, _posting_event(posting, person or SYSTEM, action))
            await connection.execute(
                "UPDATE supplier_revisions SET revision = revision + 1 WHERE supplier_id = %s",
                (request.supplier_id,),
            )
            return posting

    async def release(self, workflow_id: str, reason: str) -> None:
        """Give up the goods this workflow holds and has not sent, and say why."""
        async with self._transaction() as connection:
            await _void_ready(connection, workflow_id, reason)
            await connection.execute(
                "UPDATE postings SET detail = %s WHERE workflow_id = %s AND state = 'void'"
                " AND detail NOT LIKE 'replaced by %%'",
                (_text(reason), workflow_id),
            )

    async def take_over(self, business_key: str, workflow_id: str, run_id: str) -> None:
        """Hand the row of an earlier run of this workflow to this run."""
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "UPDATE postings SET run_id = %s, updated_at = now()"
                " WHERE business_key = %s AND workflow_id = %s AND run_id <> %s",
                (run_id, business_key, workflow_id, run_id),
            )
            if cursor.rowcount:
                posting = await _posting(connection, business_key)
                assert posting is not None
                await _insert_event(
                    connection, _posting_event(posting, SYSTEM, "posting taken over")
                )

    async def in_flight_of_run(self, workflow_id: str, run_id: str) -> str | None:
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "SELECT business_key FROM postings WHERE workflow_id = %s AND run_id = %s"
                " AND state IN ('dispatched', 'unresolved') ORDER BY created_at LIMIT 1",
                (workflow_id, run_id),
            )
            row = await cursor.fetchone()
            return None if row is None else str(row["business_key"])

    async def in_flight_of_earlier_runs(self, workflow_id: str, run_id: str) -> str | None:
        """The key of a posting that an earlier run sent, or may have, and did not settle."""
        async with self._transaction() as connection:
            cursor = await connection.execute(
                "SELECT business_key FROM postings WHERE workflow_id = %s AND run_id <> %s"
                " AND state IN ('dispatched', 'unresolved') ORDER BY created_at LIMIT 1",
                (workflow_id, run_id),
            )
            row = await cursor.fetchone()
            return None if row is None else str(row["business_key"])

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
        payload_hash: str | None = None,
    ) -> Posting | None:
        """Every change of state except those of ``reserve``. None means nothing changed.

        A move to DISPATCHED also needs the kill switch off, a mode that allows the send, and
        ``payload_hash`` of what was checked, which the row must still hold. READY is reached
        here only from UNRESOLVED, when the ledger releases a posting.
        """
        released = source is PostingState.UNRESOLVED
        if target not in POSTING_TRANSITIONS[source] or (
            target is PostingState.READY and not released
        ):
            raise IllegalTransition(f"{source} -> {target}")
        async with self._transaction() as connection:
            cursor = await connection.execute(
                _TRANSITION,
                {
                    "key": business_key,
                    "source": source,
                    "target": target,
                    "attempt": attempt,
                    "detail": _text(detail),
                    "hash": payload_hash,
                    "entry": erp_entry_id,
                    "day": settle_day,
                    "person": person_approved,
                },
            )
            if await cursor.fetchone() is None:
                return None
            posting = await _posting(connection, business_key)
            assert posting is not None
            await _insert_event(connection, _posting_event(posting, actor, f"{source} -> {target}"))
            return posting

    async def set_settle_day(self, business_key: str, attempt: int, day: date) -> None:
        async with self._transaction() as connection:
            await connection.execute(
                "UPDATE postings SET settle_day = %s WHERE business_key = %s"
                " AND attempt = %s AND state = 'unresolved' AND settle_day IS NULL",
                (day, business_key, attempt),
            )


async def _void_ready(
    connection: AsyncConnection[DictRow], workflow_id: str, detail: str, except_key: str = ""
) -> None:
    cursor = await connection.execute(
        "UPDATE postings SET state = 'void', attempt = attempt + 1, detail = %s,"
        " updated_at = now() WHERE workflow_id = %s AND state = 'ready' AND business_key <> %s"
        " RETURNING business_key",
        (_text(detail), workflow_id, except_key),
    )
    for row in await cursor.fetchall():
        posting = await _posting(connection, row["business_key"])
        assert posting is not None
        await _insert_event(connection, _posting_event(posting, SYSTEM, "ready -> void"))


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
        (
            event.workflow_id,
            event.step,
            _text(event.actor),
            _text(event.action),
            Jsonb(_clean(event.data)),
        ),
    )


def _text(text: str) -> str:
    """Without NUL, which Postgres cannot hold. Text read from a file or typed may carry it."""
    return text.replace("\x00", "")


def _clean(value: JsonValue) -> JsonValue:
    match value:
        case str():
            return _text(value)
        case list():
            return [_clean(item) for item in value]
        case dict():
            return {_text(key): _clean(item) for key, item in value.items()}
        case _:
            return value
