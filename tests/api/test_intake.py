"""No accepted file is lost or handled twice: uploads at once, a stopped API, the sweeper."""

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from erp_harness import free_port
from psycopg import AsyncConnection
from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode
from workflow_harness import System, checks, invoice_doc

from bap.contracts import Money, PostingRequest, PostingState
from bap.db.store import Posting
from bap.workflow.documents import Documents
from bap.workflow.models import InvoiceInput
from bap.workflow.posting import reference_for
from bap.workflow.probes import Point
from bap.workflow.steps import Recorded
from bap.workflow.workflow import InvoiceWorkflow
from services.api import intake
from services.api.app import create_app
from services.api.context import Context

ROOT = Path(__file__).parents[2]
CLAIRE = {"X-User": "Claire"}
NOT_STARTED = "received, not started yet"
services = pytest.mark.services


def context(system: System, tmp_path: Path) -> Context:
    return Context(
        database=system.database,
        documents=system.documents,
        temporal=system.client,
        task_queue=system.task_queue,
        erp_url=system.erp.url,
        calibration=tmp_path / "calibration.json",
        page_cache=tmp_path / "pages",
    )


@pytest.fixture
async def api(system: System, tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(create_app(context(system, tmp_path)))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        yield client


def a_file(system: System, name: str = "") -> tuple[bytes, str]:
    """Its own content, because Temporal is shared between tests. The worker can read it."""
    content = f"an invoice {name}\n%{system.task_queue}".encode()
    document = system.documents.put(content)
    recorded = Recorded(supplier_id="F001", xml=invoice_doc(), checks=checks())
    (system.recorded / f"{document}.json").write_text(recorded.model_dump_json())
    system.started.append(system.client.get_workflow_handle(document))
    return content, document


async def stored(system: System, document: str) -> None:
    """A row whose workflow was never started."""
    async with await AsyncConnection.connect(system.database.dsn) as connection:
        await connection.execute(
            "INSERT INTO invoices (document, received_on) VALUES (%s, '2026-12-02')", (document,)
        )


async def finished(system: System, document: str) -> None:
    async with asyncio.timeout(90):
        await system.client.get_workflow_handle(document).result()


async def actions(system: System, document: str) -> list[str]:
    return [event.action for event in await system.database.events(document)]


# --- uploads at once ------------------------------------------------------------------------------


def test_one_file_stored_by_many_at_once_leaves_one_file(tmp_path: Path) -> None:
    documents = Documents(tmp_path)
    content = bytes(4 * 1024 * 1024)

    with ThreadPoolExecutor(20) as pool:
        digests = set(pool.map(documents.put, [content] * 100))

    [digest] = digests
    assert [path.name for path in tmp_path.iterdir()] == [digest]


def test_a_file_that_cannot_be_stored_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(self: Path, target: Path) -> Path:
        raise OSError("no space left")

    monkeypatch.setattr(Path, "replace", full)

    with pytest.raises(OSError, match="no space left"):
        Documents(tmp_path).put(b"an invoice")

    assert list(tmp_path.iterdir()) == []


@services
async def test_twenty_uploads_of_one_file_at_once(system: System, api: httpx.AsyncClient) -> None:
    content, document = a_file(system)

    async with system.worker():
        answers = await asyncio.gather(
            *(
                api.post("/api/invoices", files={"file": ("a.xml", content)}, headers=CLAIRE)
                for _ in range(20)
            )
        )
        await finished(system, document)

    assert [a.status_code for a in answers] == [200] * 20
    assert {a.json()["id"] for a in answers} == {document}
    assert sum(a.json()["new"] for a in answers) == 1
    assert [p.name for p in system.documents.directory.iterdir()] == [document]
    listed = (await api.get("/api/invoices")).json()["items"]
    assert [item["id"] for item in listed] == [document]
    done = await actions(system, document)
    assert (done.count("uploaded"), done.count("received")) == (1, 1)


# --- a row without a workflow ---------------------------------------------------------------------


@services
async def test_a_start_that_fails_keeps_the_row_for_the_sweeper(
    system: System, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content, document = a_file(system)
    app = context(system, tmp_path)

    async def unreachable(*args: object, **kwargs: object) -> None:
        raise RPCError("unreachable", RPCStatusCode.UNAVAILABLE, b"")

    with monkeypatch.context() as down:
        down.setattr(system.client, "start_workflow", unreachable)
        with pytest.raises(RPCError):
            await intake.receive(app, content, "a.xml", date(2026, 12, 2), "Claire")

    await intake.sweep(app)

    assert "started by the sweeper" in await actions(system, document)


@services
async def test_the_sweeper_never_starts_again_what_was_stopped(
    system: System, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api: httpx.AsyncClient
) -> None:
    content, document = a_file(system)
    app = context(system, tmp_path)
    handle = system.client.get_workflow_handle(document)

    async def forgotten(*_: object) -> None:
        """As after the retention time, or with a lost volume."""

    async def upload_and_stop() -> None:
        await intake.receive(app, content, "a.xml", date(2026, 12, 2), "Claire")
        await handle.terminate("an operator")

    await upload_and_stop()
    await intake.sweep(app)
    with monkeypatch.context() as later:
        later.setattr(intake, "workflow_status", forgotten)
        await intake.sweep(app)
        await intake.sweep(app)
        [item] = (await api.get("/api/invoices")).json()["items"]

    assert item["phase"] == "gone"

    done = await actions(system, document)
    assert done == ["uploaded", "ended before it started"]

    # Uploading the file again starts it, and the sweeper looks after that run again.
    await intake.receive(app, content, "a.xml", date(2026, 12, 2), "Claire")
    assert await intake.workflow_status(app, document) is WorkflowExecutionStatus.RUNNING
    with monkeypatch.context() as later:
        later.setattr(intake, "workflow_status", forgotten)
        await intake.sweep(app)

    assert (await actions(system, document))[-1] == "started by the sweeper"


@services
async def test_the_list_says_that_an_invoice_is_not_started_and_since_when(
    system: System, api: httpx.AsyncClient
) -> None:
    await stored(system, "a" * 64)

    [item] = (await api.get("/api/invoices")).json()["items"]

    assert (item["phase"], item["reason"]) == ("reading", NOT_STARTED)
    assert item["since"] == item["received_at"]


@services
async def test_a_workflow_that_no_worker_has_taken_is_not_started_either(
    system: System, tmp_path: Path, api: httpx.AsyncClient
) -> None:
    content, _ = a_file(system)
    await intake.receive(context(system, tmp_path), content, "a.xml", date(2026, 12, 2), "Claire")

    [item] = (await api.get("/api/invoices")).json()["items"]

    assert (item["phase"], item["reason"]) == ("reading", NOT_STARTED)


@services
@pytest.mark.chaos
async def test_an_api_killed_between_the_row_and_the_start_is_repaired_once(
    system: System, tmp_path: Path
) -> None:
    content, document = a_file(system)
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    env = dict(os.environ) | {
        "PYTHONPATH": str(ROOT),
        "BAP_API_PORT": str(port),
        "BAP_DATABASE_URL": system.database.dsn,
        "BAP_DOCUMENTS": str(system.documents.directory),
        "BAP_TASK_QUEUE": system.task_queue,
        "BAP_ERP_URL": system.erp.url,
    }
    env.pop("BAP_DEMO", None)

    async with _process([str(Path(__file__).parent / "dying_api.py")], env, url) as dying:
        async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
            with pytest.raises(httpx.TransportError):
                await client.post(
                    "/api/invoices", files={"file": ("a.xml", content)}, headers=CLAIRE
                )
        assert await asyncio.to_thread(dying.wait, 10) == -9
    assert await actions(system, document) == []

    app = context(system, tmp_path)
    async with system.worker(), _process(["-m", "services.api"], env, url):
        await asyncio.gather(intake.sweep(app), intake.sweep(app))
        await finished(system, document)
        await intake.sweep(app)

    done = await actions(system, document)
    assert (done.count("started by the sweeper"), done.count("received")) == (1, 1)
    assert system.sent() == 1


class _process:
    """A Python process that serves on ``url``, killed at the end."""

    def __init__(self, arguments: list[str], env: dict[str, str], url: str) -> None:
        self.arguments, self.env, self.url = arguments, env, url

    async def __aenter__(self) -> subprocess.Popen[bytes]:
        self.process = subprocess.Popen(  # noqa: S603
            [sys.executable, *self.arguments], cwd=ROOT, env=self.env
        )
        async with asyncio.timeout(60), httpx.AsyncClient(trust_env=False) as client:
            while True:
                try:
                    (await client.get(f"{self.url}/api/healthz")).raise_for_status()
                    return self.process
                except httpx.TransportError:
                    assert self.process.poll() is None, "the API did not start"
                    await asyncio.sleep(0.05)

    async def __aexit__(self, *_: object) -> None:
        self.process.kill()
        self.process.wait(timeout=10)


# --- reservations that nobody will send ----------------------------------------------------------


def request(number: str) -> PostingRequest:
    key = f"F001|{number}|EUR|14.4"
    return PostingRequest(
        business_key=key,
        reference=reference_for(key),
        supplier_id="F001",
        invoice_number=number,
        issue_date=date(2026, 12, 1),
        order_numbers=(),
        lines=(),
        total_net=Money(amount=Decimal("12.00"), currency="EUR"),
        total_vat=Money(amount=Decimal("2.40"), currency="EUR"),
        total_gross=Money(amount=Decimal("14.40"), currency="EUR"),
    )


async def reserve(
    system: System,
    number: str,
    workflow_id: str,
    run_id: str = "first",
    *,
    attempt: int | None = None,
    person: str | None = None,
) -> Posting:
    row = await system.database.reserve(
        request(number),
        "hash",
        workflow_id,
        run_id,
        revision=await system.database.revision("F001"),
        attempt=attempt,
        person=person,
    )
    assert row is not None
    return row


async def state(system: System, number: str) -> tuple[PostingState, int]:
    row = await system.database.posting(request(number).business_key)
    assert row is not None
    return row.state, row.attempt


async def waiting_workflow(system: System, name: str) -> str:
    """Running, on a queue that no worker reads."""
    _, document = a_file(system, name)
    await system.client.start_workflow(
        InvoiceWorkflow.run,
        InvoiceInput(document=document, received_on=date(2026, 12, 2)),
        id=document,
        task_queue=f"{system.task_queue}-nobody",
    )
    return document


@services
async def test_only_a_reservation_without_a_living_workflow_becomes_void(
    system: System, tmp_path: Path
) -> None:
    running = await waiting_workflow(system, "running")
    ended = await waiting_workflow(system, "ended")
    await system.client.get_workflow_handle(ended).terminate("test")
    await reserve(system, "RUNNING", running)
    await reserve(system, "ENDED", ended)
    await reserve(system, "UNKNOWN", f"no-workflow-{system.task_queue}")
    await reserve(system, "SENT", f"gone-{system.task_queue}")
    sent = request("SENT").business_key
    await system.database.transition(
        sent, PostingState.READY, PostingState.DISPATCHED, attempt=1, payload_hash="hash"
    )

    await intake.sweep(context(system, tmp_path))
    await intake.sweep(context(system, tmp_path))

    assert await state(system, "RUNNING") == (PostingState.READY, 1)
    assert await state(system, "ENDED") == (PostingState.VOID, 2)
    assert await state(system, "UNKNOWN") == (PostingState.VOID, 2)
    assert await state(system, "SENT") == (PostingState.DISPATCHED, 1)
    assert (await actions(system, ended)).count("ready -> void") == 1
    # A late dispatch of the attempt it freed finds nothing.
    late = await system.database.transition(
        request("ENDED").business_key,
        PostingState.READY,
        PostingState.DISPATCHED,
        attempt=1,
        payload_hash="hash",
    )
    assert late is None


@services
async def test_a_reservation_of_a_terminated_workflow_is_freed(
    system: System, tmp_path: Path
) -> None:
    content, document = a_file(system)
    reserved = asyncio.Event()

    async def stall(point: str) -> None:
        if point == Point.PREPARE_AFTER:
            reserved.set()
            await asyncio.sleep(60)

    app = context(system, tmp_path)
    async with system.worker(stall):
        await intake.receive(app, content, "a.xml", date(2026, 12, 2), "Claire")
        async with asyncio.timeout(90):
            await reserved.wait()
        await intake.sweep(app)
        [before] = await system.database.ready_postings()
        await system.client.get_workflow_handle(document).terminate("an operator")
        await intake.sweep(app)

    row = await system.database.posting(before.request.business_key)
    assert row is not None
    assert (row.state, row.attempt) == (PostingState.VOID, before.attempt + 1)
    assert system.sent() == 0


@services
async def test_a_run_that_reserves_after_the_sweeper_asked_keeps_its_row(
    system: System, tmp_path: Path
) -> None:
    workflow_id = f"no-workflow-{system.task_queue}"
    await reserve(system, "TWICE", workflow_id)

    async def uploaded_again(point: str) -> None:
        if point == intake.ASKED:
            await reserve(system, "TWICE", workflow_id, "second", attempt=1, person="Claire")

    await intake.sweep(replace(context(system, tmp_path), probe=uploaded_again))

    assert await state(system, "TWICE") == (PostingState.READY, 2)


@services
async def test_a_sweeper_that_cannot_ask_temporal_frees_nothing(
    system: System, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await reserve(system, "KEPT", f"no-workflow-{system.task_queue}")

    async def unreachable(*args: object) -> None:
        raise RPCError("unreachable", RPCStatusCode.UNAVAILABLE, b"")

    monkeypatch.setattr(intake, "workflow_status_of", unreachable)

    with pytest.raises(RPCError):
        await intake.sweep(context(system, tmp_path))

    assert await state(system, "KEPT") == (PostingState.READY, 1)
