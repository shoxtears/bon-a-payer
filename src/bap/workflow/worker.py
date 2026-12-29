"""``python -m bap.workflow.worker``: the workflow with the real reading and judging steps."""

import asyncio
import functools
import hashlib
import json
import os
import re
import signal
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import anthropic
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import ValidationError
from temporalio import activity
from temporalio.client import Client
from temporalio.common import VersioningBehavior, WorkerDeploymentVersion
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Worker, WorkerDeploymentConfig

from bap import telemetry
from bap.contracts import (
    CheckResult,
    InvoiceReading,
    Model,
    OrderLink,
    Records,
)
from bap.db import DEFAULT_DSN
from bap.db.store import Database
from bap.erp_client import DEFAULT_URL
from bap.extract.arms import Arm
from bap.extract.router import Router
from bap.pipeline import LiveSteps, source_of, supplier_of
from bap.risk.calibrate import Certificate
from bap.risk.release import Release, differences, release
from bap.workflow.activities import Heartbeats, ReadingActivities
from bap.workflow.documents import Documents
from bap.workflow.models import Note
from bap.workflow.posting import values_of
from bap.workflow.posting_activities import PostingActivities, Timing
from bap.workflow.probes import Probe, no_probe
from bap.workflow.steps import Threshold
from bap.workflow.workflow import InvoiceWorkflow

TASK_QUEUE = "bap-invoices"
CALIBRATION = Path("reports/v2/calibration.json")
DEMO_CALIBRATION = Path("fixtures/demo/calibration.json")
GATEWAY_URL = "http://127.0.0.1:8202"
SHUTDOWN_LIMIT = timedelta(seconds=20)
"""How long running activities may take to finish after SIGTERM. A dispatch starts to send
within 5 s of its mark and its request ends 10 s later (``Timing``), so 20 s let it record the
answer. The rest of a grace period of 30 s is for cancelling what is left and for the exit."""


# --- the certified thresholds and the dial -------------------------------------------------------


class _Calibration(Model, extra="ignore"):
    certificates: tuple[Certificate, ...]
    release: Release | None = None
    """The software that the certificates were made for."""


def calibration_path(env: Mapping[str, str]) -> Path:
    """The demo has its own until there is a report."""
    if named := env.get("BAP_CALIBRATION"):
        return Path(named)
    if env.get("BAP_DEMO") == "1" and not CALIBRATION.exists():
        return DEMO_CALIBRATION
    return CALIBRATION


@functools.cache
def installed() -> Release:
    """The software of this process, as it was when it was first asked for."""
    return release()


def release_hash(software: Release) -> str:
    return hashlib.sha256(software.model_dump_json().encode()).hexdigest()


def build_id() -> str:
    """Names this worker to Temporal: the hash that the audit trail records as ``release``.

    It covers the code of the workflow and of its activities, the prompts, models, settings and
    libraries. A pinned workflow keeps its activities on workers of the same build, so all of
    them have to be in it. The thresholds and the dial are data and are not in it: workers that
    differ only there are one version.
    """
    return release_hash(installed())


@dataclass(frozen=True)
class Certification:
    """What a calibration report certifies for one software."""

    certificates: tuple[Certificate, ...] = ()
    differences: tuple[str, ...] = ()
    """Why the report certifies nothing."""

    @property
    def reason(self) -> str:
        """For a person; empty when the report is for this software."""
        if not self.differences:
            return ""
        if self.differences == (_NO_REPORT,):
            return _NO_REPORT
        return f"no threshold is certified for this software: {'; '.join(self.differences)}"


_NO_REPORT = "there is no calibration report yet"


def certification(path: Path, software: Release) -> Certification:
    if not path.exists():
        return Certification(differences=(_NO_REPORT,))
    try:
        report = _Calibration.model_validate_json(path.read_bytes())
    except ValidationError:
        other = "the calibration report was written for another version of this software"
        return Certification(differences=(other,))
    if report.release is None:
        unnamed = "the calibration report does not say which software it was made for"
        return Certification(differences=(unnamed,))
    if found := differences(software, report.release):
        return Certification(differences=tuple(found))
    return Certification(report.certificates)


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
    """The setting and its event, in one transaction."""
    async with await AsyncConnection.connect(database.dsn) as connection:
        cursor = await connection.execute("SELECT dial_alpha FROM settings FOR UPDATE")
        row = await cursor.fetchone()
        assert row is not None
        await connection.execute("UPDATE settings SET dial_alpha = %s", (alpha,))
        await connection.execute(
            "INSERT INTO events (workflow_id, actor, action, data)"
            " VALUES ('settings', %s, 'dial changed', %s)",
            (_text(actor), Jsonb({"old": str(row[0]), "new": str(alpha)})),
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
        self.software = installed()
        # pdfium must not be entered by two threads at once.
        self._pdf = asyncio.Lock()

    async def _reading[**P, T](self, run: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        await self._pdf.acquire()
        thread = asyncio.create_task(super()._reading(run, *args, **kwargs))
        thread.add_done_callback(self._ended)
        return await asyncio.shield(thread)

    def _ended(self, thread: asyncio.Task[object]) -> None:
        """A cancelled activity ends at once, its thread does not: the lock stays until it has.

        Nobody waits for the error of such a thread. The next attempt meets it again.
        """
        self._pdf.release()
        if not thread.cancelled():
            thread.exception()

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
        for certificate in self.certification().certificates:
            if certificate.stop.alpha == alpha:
                return Threshold(threshold=certificate.threshold, alpha=alpha)
        return Threshold(alpha=alpha)

    def certification(self) -> Certification:
        """The report is read each time, the software was fixed at the start."""
        return certification(self.calibration, self.software)


class Recording(ReadingActivities):
    """Writes beside each decision which software made it and why nothing is certified for it."""

    def __init__(
        self,
        database: Database,
        steps: WorkerSteps,
        documents: Documents,
        erp_url: str,
        probe: Probe = no_probe,
    ) -> None:
        super().__init__(database, steps, documents, erp_url, probe)
        self.worker_steps = steps

    @activity.defn
    async def record(self, note: Note) -> None:
        if note.action == "decided":
            data = json.loads(note.data) | {
                "release": release_hash(self.worker_steps.software),
                "certificate": list(self.worker_steps.certification().differences),
            }
            note = note.model_copy(update={"data": json.dumps(data)})
        await super().record(note)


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
    return await Client.connect(
        address,
        data_converter=pydantic_data_converter,
        identity=identity,
        interceptors=telemetry.interceptors(),
    )


def make_worker(
    client: Client,
    task_queue: str,
    reading: ReadingActivities,
    posting: PostingActivities,
    *,
    versioned: bool = False,
    graceful: timedelta = timedelta(),
) -> Worker:
    """``versioned``: Temporal routes by build ID, and every invoice stays on the build that
    began it. Such a worker gets no new invoice until its build is made current
    (``docs/UPGRADE.md``).
    """
    behavior = VersioningBehavior.PINNED if versioned else VersioningBehavior.UNSPECIFIED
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
        interceptors=[Heartbeats(), *telemetry.activity_interceptors(reading.database)],
        graceful_shutdown_timeout=graceful,
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(deployment_name=task_queue, build_id=build_id()),
            use_worker_versioning=versioned,
            default_versioning_behavior=behavior,
        ),
    )


async def serve(worker: Worker) -> None:
    """Run until SIGTERM or SIGINT. Then take no new work and let running activities finish.

    A process 1 without a handler ignores SIGTERM and would be killed after the grace period.
    """
    stop = asyncio.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(number, stop.set)
    running = asyncio.create_task(worker.run())
    stopping = asyncio.create_task(stop.wait())
    await asyncio.wait((running, stopping), return_when=asyncio.FIRST_COMPLETED)
    if stop.is_set():
        await worker.shutdown()
    stopping.cancel()
    await running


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
    telemetry.start("worker", env=env)
    reading = Recording(database, steps, documents, erp_url, probe)
    posting = PostingActivities(database, steps, erp_url, Timing(commit_delay=delay), probe)
    client = await connect(env.get("BAP_TEMPORAL", "127.0.0.1:7233"))
    task_queue = env.get("BAP_TASK_QUEUE", TASK_QUEUE)
    versioned = env.get("BAP_WORKER_VERSIONING") == "1"
    worker = make_worker(
        client, task_queue, reading, posting, versioned=versioned, graceful=SHUTDOWN_LIMIT
    )
    await serve(worker)
    telemetry.shutdown()


async def _main(probe: Probe) -> None:
    await run(os.environ, probe)
    # A model call runs in a thread, which cannot be cancelled: the interpreter would wait for
    # it beyond the grace period. Its activity has been reported and is tried again.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


if __name__ == "__main__":
    probe = no_probe
    if os.environ.get("BAP_DEMO") == "1":
        from bap.demo.crash import probe_for

        probe = probe_for(os.environ)
    asyncio.run(_main(probe))
