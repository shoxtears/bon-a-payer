"""Reads for the list, the detail and the stream. Phases come from ``events`` and ``postings``."""

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal

from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from pydantic import JsonValue

from bap.contracts import CheckResult, Evidence, InvoiceDoc, InvoiceReading, Model, OrderLink
from bap.workflow.activities import named_orders
from bap.workflow.models import Review, Values
from services.api import models

# Everything since the last reception: a file that is sent again after its workflow was
# cancelled starts over, and the questions of the run before are not open.
_SUMMARIES = """
SELECT i.seq, i.document, i.file_name, i.supplier, i.number, i.total, i.currency,
       i.received_on, i.received_at, p.reference,
       CASE
           WHEN f.data IS NOT NULL THEN CASE f.data->>'state' WHEN 'posted' THEN 'posted'
                                        ELSE 'held' END
           WHEN q.data->>'kind' = 'review' THEN 'awaiting_review'
           WHEN q.data->>'kind' = 'ledger' THEN 'unresolved'
           WHEN p.state = 'dispatched' THEN 'reconciling'
           WHEN p.state IS NOT NULL OR EXISTS (
               SELECT 1 FROM events WHERE workflow_id = i.document AND id > s.since
               AND action = 'decided') THEN 'posting'
           ELSE 'reading'
       END AS phase,
       coalesce(f.data->>'reason', q.data->>'reason', p.detail, '') AS reason,
       q.data AS question
FROM invoices i
CROSS JOIN LATERAL (
    SELECT coalesce(max(id), 0) AS since FROM events
    WHERE workflow_id = i.document AND action = 'received') s
LEFT JOIN LATERAL (
    SELECT data FROM events WHERE workflow_id = i.document AND id > s.since
    AND action = 'finished' ORDER BY id DESC LIMIT 1) f ON true
LEFT JOIN LATERAL (
    SELECT a.data FROM events a WHERE a.workflow_id = i.document AND a.id > s.since
    AND a.action = 'asked' AND NOT EXISTS (
        SELECT 1 FROM events b WHERE b.workflow_id = i.document AND b.id > a.id
        AND b.action IN ('approved', 'rejected', 'ledger accepted'))
    ORDER BY a.id DESC LIMIT 1) q ON f.data IS NULL
LEFT JOIN LATERAL (
    SELECT reference, state, detail FROM postings WHERE workflow_id = i.document
    ORDER BY updated_at DESC LIMIT 1) p ON true
"""

_PHASES = {
    models.View.REVIEW: models.Phase.AWAITING_REVIEW,
    models.View.UNRESOLVED: models.Phase.UNRESOLVED,
    models.View.POSTED: models.Phase.POSTED,
    models.View.HELD: models.Phase.HELD,
}


class Row(Model):
    seq: int
    document: str
    file_name: str
    supplier: str | None
    number: str | None
    total: Decimal | None
    currency: str | None
    received_on: date
    received_at: datetime
    reference: str | None
    phase: models.Phase
    reason: str
    question: dict[str, JsonValue] | None

    def summary(self) -> models.Summary:
        return models.Summary(
            id=self.document,
            **self.model_dump(exclude={"seq", "document", "question"}),
        )


@asynccontextmanager
async def _connect(dsn: str) -> AsyncGenerator[AsyncConnection[DictRow]]:
    async with await AsyncConnection[DictRow].connect(dsn, row_factory=dict_row) as connection:
        yield connection


async def summaries(dsn: str, view: models.View, before: int | None, limit: int) -> list[Row]:
    """Newest first, one more than ``limit`` when there is a next page."""
    async with _connect(dsn) as connection:
        cursor = await connection.execute(
            f"SELECT * FROM ({_SUMMARIES}) AS listed"  # noqa: S608 (fixed text)
            " WHERE (%(phase)s::text IS NULL OR phase = %(phase)s)"
            " AND (%(before)s::bigint IS NULL OR seq < %(before)s)"
            " ORDER BY seq DESC LIMIT %(limit)s",
            {"phase": _PHASES.get(view), "before": before, "limit": limit + 1},
        )
        return [Row.model_validate(row) for row in await cursor.fetchall()]


async def summary(dsn: str, document: str) -> Row | None:
    async with _connect(dsn) as connection:
        cursor = await connection.execute(
            f"{_SUMMARIES} WHERE i.document = %s",
            (document,),
        )
        row = await cursor.fetchone()
        return None if row is None else Row.model_validate(row)


async def events(dsn: str, document: str, after: int = 0) -> list[models.AuditEntry]:
    async with _connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT id, at, actor, action, data FROM events"
            " WHERE workflow_id = %s AND id > %s ORDER BY id",
            (document, after),
        )
        return [models.AuditEntry.model_validate(row) for row in await cursor.fetchall()]


class _Stored(Model):
    reading: InvoiceReading | None
    link: OrderLink | None
    posted_values: Values | None


async def detail(dsn: str, row: Row, pages: tuple[models.PageSize, ...]) -> models.Detail:
    async with _connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT reading, link, posted_values FROM invoices WHERE document = %s",
            (row.document,),
        )
        stored = _Stored.model_validate(await cursor.fetchone())
        cursor = await connection.execute(
            "SELECT state, reference, attempt, erp_entry_id, detail, payload_hash, request,"
            " updated_at FROM postings WHERE workflow_id = %s ORDER BY updated_at DESC LIMIT 1",
            (row.document,),
        )
        found = await cursor.fetchone()
    posting = None if found is None else models.PostingRow.model_validate(found)
    trail = await events(dsn, row.document)
    reading = stored.reading
    xml = None if reading is None else reading.xml
    page = None if reading is None else reading.page
    source = xml or page
    question = row.question or {}
    waiting = row.phase in (models.Phase.AWAITING_REVIEW, models.Phase.UNRESOLVED)
    number = question.get("question")
    number = number if waiting and isinstance(number, int) else None
    review = row.phase is models.Phase.AWAITING_REVIEW
    return models.Detail(
        summary=row.summary(),
        question=number if review else None,
        attempt=None if review else number,
        values=_values(stored.posted_values, trail),
        checks=tuple(_with_evidence(check, page, xml) for check in _checks(trail)),
        xml=xml,
        page=page,
        bindings=() if reading is None else reading.bindings,
        orders=models.Orders(
            named=() if source is None else tuple(named_orders(source)),
            link=stored.link,
            billed=() if posting is None else posting.request.order_numbers,
        ),
        posting=posting,
        events=tuple(trail),
        pages=pages,
    )


def _values(read: Values | None, trail: Sequence[models.AuditEntry]) -> Values | None:
    """With the corrections of the reviews since the last reception."""
    for entry in trail:
        if entry.action in ("approved", "rejected") and read is not None:
            read = read.corrected(Review.model_validate(entry.data["review"]).corrections)
    return read


class _Judged(Model, extra="ignore"):
    checks: tuple[CheckResult, ...]


def _checks(trail: Sequence[models.AuditEntry]) -> tuple[CheckResult, ...]:
    """The newest ten: of the decision, or newer ones that a person was asked about."""
    for entry in reversed(trail):
        data = entry.data.get("decision") if entry.action == "decided" else None
        if entry.action == "asked" and entry.data.get("kind") == "review":
            data = entry.data
        if data is not None and (checks := _Judged.model_validate(data).checks):
            return checks
    return ()


def _with_evidence(
    check: CheckResult, page: InvoiceDoc | None, xml: InvoiceDoc | None
) -> models.Check:
    evidence: list[Evidence] = []
    for doc in (page, xml):
        if doc is not None:
            tree = doc.model_dump(mode="json")
            for path in check.fields:
                evidence += _evidence(tree, path.split("."))
    return models.Check(**check.model_dump(), evidence=tuple(dict.fromkeys(evidence)))


def _evidence(node: JsonValue, path: list[str]) -> list[Evidence]:
    """Of every field under the dotted path. A list is entered by index, ``*``, or as a whole."""
    match node:
        case list():
            if path and path[0].isdecimal():
                index = int(path[0])
                return _evidence(node[index], path[1:]) if index < len(node) else []
            rest = path[1:] if path[:1] == ["*"] else path
            return [found for item in node for found in _evidence(item, rest)]
        case dict():
            if path:
                return _evidence(node.get(path[0]), path[1:])
            if "evidence" in node:
                seen = node["evidence"]
                assert isinstance(seen, list)
                return [Evidence.model_validate(item) for item in seen]
            return [found for value in node.values() for found in _evidence(value, [])]
        case _:
            return []
