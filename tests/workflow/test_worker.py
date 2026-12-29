"""The worker's steps: the certified threshold at the stop of the dial, and what they keep."""

import asyncio
import gc
import json
import threading
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from erp_harness import world
from psycopg import AsyncConnection, errors
from temporalio.testing import ActivityEnvironment
from workflow_harness import database_schema, full_doc

from bap import pipeline
from bap.contracts import InvoiceReading
from bap.db.store import Database
from bap.extract.arms import PageReading
from bap.risk.calibrate import STOPS, Certificate
from bap.risk.release import Release, release
from bap.workflow.documents import Documents
from bap.workflow.models import Note
from bap.workflow.steps import Threshold
from bap.workflow.worker import (
    Recording,
    WorkerSteps,
    certification,
    dial_alpha,
    release_hash,
    set_dial,
)

pytestmark = pytest.mark.services


class NoArm:
    def extract(self, content: bytes) -> PageReading:
        raise AssertionError("no page to read")


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    async with database_schema() as database:
        yield database


def report(path: Path, thresholds: tuple[int | None, ...], made_for: Release | None = None) -> Path:
    entries = [
        Certificate(stop=stop, start=0, threshold=threshold, steps=(), sample_size=100)
        for stop, threshold in zip(STOPS, thresholds, strict=True)
    ]
    body = ",".join(entry.model_dump_json() for entry in entries)
    software = (made_for or release()).model_copy(update={"calibration_data": "of the sample"})
    path.write_text(
        f'{{"note": "other keys are ignored", "release": {software.model_dump_json()},'
        f' "certificates": [{body}]}}'
    )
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
    found = certification(tmp_path / "missing.json", release())

    assert found.certificates == ()
    assert found.reason == "there is no calibration report yet"


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"code": "other"}, "the code that decides differs"),
        ({"prompts": {"extract/prompts/page.md": "other"}}, "prompts: "),
        ({"models": {"extraction": "other", "order_agent": "other"}}, "models: extraction differs"),
    ],
)
async def test_a_certificate_for_other_software_certifies_nothing(
    tmp_path: Path, database: Database, change: dict[str, object], says: str
) -> None:
    path = tmp_path / "calibration.json"
    report(path, (3, 3, 3), release().model_copy(update=change))

    assert await worker_steps(tmp_path, database).current_threshold() == Threshold(
        alpha=Decimal("0.01")
    )
    found = certification(path, release())
    assert found.certificates == ()
    assert found.reason.startswith("no threshold is certified for this software: ")
    assert says in found.reason


def test_a_report_that_names_no_software_certifies_nothing(tmp_path: Path) -> None:
    path = tmp_path / "calibration.json"
    path.write_text('{"certificates": []}')

    assert certification(path, release()).reason == (
        "no threshold is certified for this software: "
        "the calibration report does not say which software it was made for"
    )


def test_a_report_of_an_older_version_certifies_nothing(tmp_path: Path) -> None:
    path = tmp_path / "calibration.json"
    older = release().model_dump_json(exclude={"files"})
    path.write_text(f'{{"release": {older}, "certificates": []}}')

    assert certification(path, release()).reason == (
        "no threshold is certified for this software: "
        "the calibration report was written for another version of this software"
    )


async def test_a_change_of_the_dial_and_its_event_are_one_transaction(database: Database) -> None:
    async with await AsyncConnection.connect(database.dsn) as connection:
        await connection.execute(
            "CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql"
            " AS 'BEGIN RAISE EXCEPTION ''no events''; END'"
        )
        await connection.execute(
            "CREATE TRIGGER refuse BEFORE INSERT ON events FOR EACH ROW EXECUTE FUNCTION refuse()"
        )

    with pytest.raises(errors.RaiseException):
        await set_dial(database, Decimal("0.05"), "Claire")

    assert await dial_alpha(database.dsn) == Decimal("0.01")


async def test_each_decision_is_recorded_with_the_software_it_was_made_by(
    tmp_path: Path, database: Database
) -> None:
    steps = worker_steps(tmp_path, database)
    report(tmp_path / "calibration.json", (3, 3, 3), release().model_copy(update={"code": "old"}))
    recording = Recording(database, steps, Documents(tmp_path), "http://127.0.0.1:1")
    decided = json.dumps({"mode": "automatic", "decision": {"threshold": None, "alpha": "0.01"}})

    for step, action in (("note:1", "decided"), ("note:2", "finished")):
        note = Note(step=step, actor="system", action=action, data=decided)
        await ActivityEnvironment().run(recording.record, note)

    first, second = await database.events("test")
    assert first.data["release"] == release_hash(release())
    assert first.data["certificate"] == ["the code that decides differs"]
    assert first.data["decision"] == second.data["decision"]
    assert "release" not in second.data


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


@pytest.mark.parametrize("error", [None, ValueError("not a PDF")], ids=["read", "failed"])
async def test_a_cancelled_reading_ends_at_once_and_keeps_pdfium_until_its_thread_has_ended(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    error: ValueError | None,
) -> None:
    entered: list[bytes] = []
    done = threading.Event()
    unread: list[dict[str, object]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _, context: unread.append(context))

    def slow(content: bytes) -> None:
        entered.append(content)
        if len(entered) == 1:
            done.wait(10)
            if error:
                raise error

    monkeypatch.setattr(pipeline, "xml_of", slow)
    steps = worker_steps(tmp_path, database)
    document = steps.documents.put(b"an invoice")
    first = asyncio.create_task(steps.read_xml(document))
    async with asyncio.timeout(5):
        while not entered:
            await asyncio.sleep(0.01)
    first.cancel()
    try:
        async with asyncio.timeout(2):
            with pytest.raises(asyncio.CancelledError):
                await first
        second = asyncio.create_task(steps.read_xml(document))
        await asyncio.sleep(0.2)
        beside = len(entered) - 1
    finally:
        done.set()
    async with asyncio.timeout(5):
        await second
    gc.collect()  # an error that nobody has read is reported when its task goes

    assert (beside, len(entered)) == (0, 2)
    assert unread == []
