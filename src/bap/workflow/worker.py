"""``python -m bap.workflow.worker``: the workflow with the real reading and judging steps."""

import asyncio
import json
import os
import re
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from pathlib import Path

import anthropic
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Worker

from bap.contracts import (
    CheckResult,
    FieldBinding,
    InvoiceDoc,
    InvoiceReading,
    Model,
    OrderLink,
    Records,
)
from bap.db import DEFAULT_DSN
from bap.db.store import Database, Event
from bap.erp_client import DEFAULT_URL
from bap.extract.arms import Arm
from bap.extract.router import Router
from bap.pipeline import LiveSteps, source_of, supplier_of
from bap.risk.calibrate import Certificate
from bap.workflow.activities import Heartbeats, ReadingActivities
from bap.workflow.documents import Documents
from bap.workflow.posting import values_of
from bap.workflow.posting_activities import PostingActivities, Timing
from bap.workflow.probes import Probe, no_probe
from bap.workflow.steps import Threshold
from bap.workflow.workflow import InvoiceWorkflow

TASK_QUEUE = "bap-invoices"
CALIBRATION = Path("reports/calibration.json")
DEMO_CALIBRATION = Path("fixtures/demo/calibration.json")
GATEWAY_URL = "http://127.0.0.1:8202"


# --- the certified thresholds and the dial -------------------------------------------------------


class _Calibration(Model, extra="ignore"):
    certificates: tuple[Certificate, ...]


def calibration_path(env: Mapping[str, str]) -> Path:
    """The demo has its own until there is a report."""
    if named := env.get("BAP_CALIBRATION"):
        return Path(named)
    if env.get("BAP_DEMO") == "1" and not CALIBRATION.exists():
        return DEMO_CALIBRATION
    return CALIBRATION


def certificates(path: Path) -> tuple[Certificate, ...]:
    """Nothing is certified while there is no report."""
    if not path.exists():
        return ()
    return _Calibration.model_validate_json(path.read_bytes()).certificates


async def dial_alpha(dsn: str) -> Decimal:
    """The stop of the dial in force."""
    async with await AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute("SELECT dial_alpha FROM settings")
        row = await cursor.fetchone()
    assert row is not None
    alpha = row[0]
    assert isinstance(alpha, Decimal)
    return alpha


async def set_dial(database: Database, alpha: Decimal, actor: str) -> None:
    old = await dial_alpha(database.dsn)
    async with await AsyncConnection.connect(database.dsn) as connection:
        await connection.execute("UPDATE settings SET dial_alpha = %s", (alpha,))
    await database.record(
        Event(
            workflow_id="settings",
            step=None,
            actor=actor,
            action="dial changed",
            data={"old": str(old), "new": str(alpha)},
        )
    )


# --- the steps -----------------------------------------------------------------------------------


class WorkerSteps(LiveSteps):
    """``LiveSteps`` that keeps what it read for the interface and asks the dial each time."""

    def __init__(
        self,
        documents: Documents,
        erp_url: str,
        arm: Arm,
        *,
        dsn: str,
        calibration: Path = CALIBRATION,
    ) -> None:
        super().__init__(documents, erp_url, arm)
        self.dsn = dsn
        self.calibration = calibration
        # pdfium must not be entered by two threads at once.
        self._pdf = asyncio.Lock()

    async def read_xml(self, document: str) -> InvoiceDoc | None:
        async with self._pdf:
            return await super().read_xml(document)

    async def read_page(self, document: str) -> InvoiceDoc | None:
        async with self._pdf:
            return await super().read_page(document)

    async def verify_bindings(
        self, document: str, xml: InvoiceDoc | None, page: InvoiceDoc | None
    ) -> tuple[FieldBinding, ...]:
        async with self._pdf:
            return await super().verify_bindings(document, xml, page)

    async def run_checks(
        self,
        document: str,
        reading: InvoiceReading,
        records: Records,
        received_on: date,
        link: OrderLink | None,
    ) -> tuple[CheckResult, ...]:
        await keep_reading(self.dsn, document, reading, records, link)
        return await super().run_checks(document, reading, records, received_on, link)

    async def current_threshold(self) -> Threshold:
        alpha = await dial_alpha(self.dsn)
        for certificate in certificates(self.calibration):
            if certificate.stop.alpha == alpha:
                return Threshold(threshold=certificate.threshold, alpha=alpha)
        return Threshold(alpha=alpha)


async def keep_reading(
    dsn: str, document: str, reading: InvoiceReading, records: Records, link: OrderLink | None
) -> None:
    """For the interface: the invoice as read and what would be posted."""
    source = source_of(reading)
    values = values_of(source, supplier_of(source, records.suppliers))
    async with await AsyncConnection.connect(dsn) as connection:
        await connection.execute(
            "UPDATE invoices SET supplier = %s, number = %s, total = %s, currency = %s,"
            " reading = %s, link = %s, posted_values = %s WHERE document = %s",
            (
                _text(source.supplier.name.value),
                _text(values.number),
                values.total_gross,
                values.currency,
                _jsonb(reading),
                None if link is None else _jsonb(link),
                _jsonb(values),
                document,
            ),
        )


def _text(text: str | None) -> str | None:
    """Postgres cannot hold NUL, and text read from a file may carry it."""
    return None if text is None else text.replace("\x00", "")


def _jsonb(model: Model) -> Jsonb:
    return Jsonb(model.model_dump(mode="json"), dumps=_dumps)


def _dumps(value: object) -> str:
    """JSON without the escape of NUL; a backslash that is part of the text stays."""
    return re.sub(r"(?<!\\)((?:\\\\)*)\\u0000", r"\1", json.dumps(value))


# --- the process ---------------------------------------------------------------------------------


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
            posting.release,
            posting.reconcile,
            posting.resolve_from_ledger,
        ],
        interceptors=[Heartbeats()],
    )


async def run(env: Mapping[str, str], probe: Probe = no_probe) -> None:
    dsn = env.get("BAP_DATABASE_URL", DEFAULT_DSN)
    erp_url = env.get("BAP_ERP_URL", DEFAULT_URL)
    delay = float(env.get("BAP_ERP_COMMIT_DELAY", "30"))
    documents = Documents(Path(env.get("BAP_DOCUMENTS", "var/documents")))
    model = anthropic.Anthropic(
        base_url=env.get("BAP_GATEWAY_URL", GATEWAY_URL),
        api_key="unused",  # the gateway holds the key
        default_headers={"x-bap-label": env.get("BAP_GATEWAY_LABEL", "worker")},
    )
    steps = WorkerSteps(
        documents,
        erp_url,
        Router(model),
        dsn=dsn,
        calibration=calibration_path(env),
    )
    database = Database(dsn)
    reading = ReadingActivities(database, steps, documents, erp_url, probe)
    posting = PostingActivities(database, steps, erp_url, Timing(commit_delay=delay), probe)
    client = await connect(env.get("BAP_TEMPORAL", "127.0.0.1:7233"))
    task_queue = env.get("BAP_TASK_QUEUE", TASK_QUEUE)
    await make_worker(client, task_queue, reading, posting).run()


if __name__ == "__main__":
    probe = no_probe
    if os.environ.get("BAP_DEMO") == "1":
        from bap.demo.crash import probe_for

        probe = probe_for(os.environ)
    asyncio.run(run(os.environ, probe))
