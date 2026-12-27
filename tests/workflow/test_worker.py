"""The worker's steps: the certified threshold at the stop of the dial, and what they keep."""

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from erp_harness import world
from psycopg import AsyncConnection
from workflow_harness import database_schema, full_doc

from bap.contracts import InvoiceReading
from bap.db.store import Database
from bap.extract.arms import PageReading
from bap.risk.calibrate import STOPS, Certificate
from bap.workflow.documents import Documents
from bap.workflow.steps import Threshold
from bap.workflow.worker import WorkerSteps, certificates, set_dial

pytestmark = pytest.mark.services


class NoArm:
    def extract(self, content: bytes) -> PageReading:
        raise AssertionError("no page to read")


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    async with database_schema() as database:
        yield database


def report(path: Path, thresholds: tuple[int | None, ...]) -> Path:
    entries = [
        Certificate(stop=stop, start=0, threshold=threshold, steps=(), sample_size=100)
        for stop, threshold in zip(STOPS, thresholds, strict=True)
    ]
    body = ",".join(entry.model_dump_json() for entry in entries)
    path.write_text(f'{{"note": "other keys are ignored", "certificates": [{body}]}}')
    return path


def worker_steps(tmp_path: Path, database: Database) -> WorkerSteps:
    return WorkerSteps(
        Documents(tmp_path),
        "http://127.0.0.1:1",
        NoArm(),
        dsn=database.dsn,
        calibration=tmp_path / "calibration.json",
    )


async def test_the_threshold_follows_the_dial_at_each_decision(
    tmp_path: Path, database: Database
) -> None:
    steps = worker_steps(tmp_path, database)
    assert await steps.current_threshold() == Threshold(alpha=Decimal("0.01"))

    report(tmp_path / "calibration.json", (None, 1, 2))
    assert (await steps.current_threshold()).threshold is None

    await set_dial(database, Decimal("0.05"), "Claire")

    assert await steps.current_threshold() == Threshold(threshold=2, alpha=Decimal("0.05"))
    assert [e.action for e in await database.events("settings")][-1] == "dial changed"


def test_without_a_report_nothing_is_certified(tmp_path: Path) -> None:
    assert certificates(tmp_path / "missing.json") == ()


async def test_what_was_read_is_kept_for_the_interface(tmp_path: Path, database: Database) -> None:
    steps = worker_steps(tmp_path, database)
    doc = full_doc("FA-9\x00\\u0000")
    async with await AsyncConnection.connect(database.dsn) as connection:
        await connection.execute(
            "INSERT INTO invoices (document, received_on) VALUES ('d', '2026-12-02')"
        )

    await steps.run_checks("d", InvoiceReading(xml=doc), world(), date(2026, 12, 2), None)

    async with await AsyncConnection.connect(database.dsn) as connection:
        cursor = await connection.execute(
            "SELECT supplier, number, total, reading->'xml'->'number'->>'value' FROM invoices"
        )
        assert await cursor.fetchone() == (
            "Visserie Durand",
            "FA-9\\u0000",
            doc.total_gross.value,
            "FA-9\\u0000",
        )
