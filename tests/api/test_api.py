"""The API against the workflow harness: a real database, Temporal, the ERP and a worker."""

import asyncio
import io
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
import uvicorn
from psycopg import AsyncConnection
from pydantic import JsonValue
from reportlab.pdfgen.canvas import Canvas
from temporalio.client import WorkflowExecutionStatus
from workflow_harness import REFERENCE, System, checks, full_doc, invoice_doc

from bap.contracts import (
    BBox,
    CheckName,
    CheckResult,
    CheckStatus,
    Evidence,
    EvidenceSource,
    Field,
    InvoiceReading,
    Mode,
    OrderLink,
    Records,
)
from bap.db.store import Event
from bap.risk.calibrate import STOPS, Certificate
from bap.risk.release import Release
from bap.workflow import worker
from bap.workflow.models import InvoiceInput
from bap.workflow.steps import Recorded, RecordedSteps
from bap.workflow.workflow import InvoiceWorkflow
from services.api import cases, views
from services.api.app import MAX_BODY, create_app
from services.api.context import Context
from services.api.schema import document as openapi_document

pytestmark = pytest.mark.services

CLAIRE = {"X-User": "Claire"}
ROOT = Path(__file__).parents[2]


class Keeping(RecordedSteps):
    """Recorded reading that is kept for the interface, as the worker keeps the live one."""

    dsn: str

    async def run_checks(
        self,
        document: str,
        reading: InvoiceReading,
        records: Records,
        received_on: date,
        link: OrderLink | None,
    ) -> tuple[CheckResult, ...]:
        await worker.keep_reading(self.dsn, document, reading, records, link)
        return await super().run_checks(document, reading, records, received_on, link)


@pytest.fixture(autouse=True)
def keeping(system: System) -> None:
    system.steps = Keeping(system.recorded)
    system.steps.dsn = system.database.dsn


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


def http(app_context: Context) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(create_app(app_context), raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1")


@pytest.fixture
async def api(system: System, tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    async with http(context(system, tmp_path)) as client:
        yield client


def unique(system: System, content: bytes) -> bytes:
    """The workflow id is the hash of the file, and Temporal is shared between tests."""
    if content.startswith(b"%PDF"):  # must end with its end marker; its title is already unique
        return content
    return content + f"\n%{system.task_queue}".encode()


def answer(system: System, content: bytes, recorded: Recorded) -> None:
    """What the worker's recorded steps say about this file."""
    document = system.documents.put(content)
    (system.recorded / f"{document}.json").write_text(recorded.model_dump_json())


async def upload(
    system: System,
    api: httpx.AsyncClient,
    content: bytes = b"an invoice",
    recorded: Recorded | None = None,
) -> str:
    content = unique(system, content)
    plain = Recorded(supplier_id="F001", xml=invoice_doc(), checks=checks())
    answer(system, content, recorded or plain)
    response = await api.post(
        "/api/invoices",
        files={"file": ("invoice.xml", content)},
        data={"received_on": "2026-12-02"},
        headers=CLAIRE,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    system.started.append(system.client.get_workflow_handle(body["id"]))
    return body["id"]


async def until(api: httpx.AsyncClient, invoice: str, phase: str) -> dict[str, object]:
    async with asyncio.timeout(90):
        while True:
            body = (await api.get(f"/api/invoices/{invoice}")).json()
            if body["summary"]["phase"] == phase:
                return body
            await asyncio.sleep(0.1)


async def listed(api: httpx.AsyncClient, view: str) -> list[str]:
    response = await api.get("/api/invoices", params={"view": view})
    return [item["id"] for item in response.json()["items"]]


def held() -> Recorded:
    """Vetoed by a check, so it waits for a person."""
    return Recorded(supplier_id="F001", xml=full_doc(), checks=checks(price=CheckStatus.FAILED))


async def test_upload_starts_one_workflow_and_the_same_file_returns_it(
    system: System, api: httpx.AsyncClient
) -> None:
    async with system.worker():
        first = await upload(system, api)
        await until(api, first, "posted")

        again = await api.post(
            "/api/invoices",
            files={"file": ("copy.xml", unique(system, b"an invoice"))},
            headers=CLAIRE,
        )

    assert again.json() == {"id": first, "new": False}
    assert await listed(api, "all") == [first]
    assert system.sent() == 1


async def test_the_demo_replaces_a_workflow_that_its_books_do_not_know(
    system: System, tmp_path: Path
) -> None:
    content = unique(system, b"an invoice")
    document = system.documents.put(content)
    given = InvoiceInput(document=document, received_on=date(2026, 12, 2))
    orphan, development = [
        await system.client.start_workflow(
            InvoiceWorkflow.run, given, id=workflow_id, task_queue="nobody-listens"
        )
        for workflow_id in (f"demo-{document}", document)
    ]
    system.started += [orphan, development]

    async with system.worker(), http(replace(context(system, tmp_path), demo=True)) as api:
        answer(system, content, Recorded(supplier_id="F001", xml=invoice_doc(), checks=checks()))
        response = await api.post(
            "/api/invoices",
            files={"file": ("invoice.xml", content)},
            data={"received_on": "2026-12-02"},
            headers=CLAIRE,
        )
        assert response.json() == {"id": document, "new": True}
        body = await until(api, document, "posted")
        of_development = await development.describe()

    assert of_development.status is WorkflowExecutionStatus.RUNNING
    assert body["events"][0]["action"] == "uploaded"


async def test_a_waiting_invoice_says_what_holds_it(system: System, api: httpx.AsyncClient) -> None:
    async with system.worker():
        invoice = await upload(system, api, b"held", held())
        body = await until(api, invoice, "awaiting_review")

    price = next(c for c in body["checks"] if c["name"] == "price")
    assert body["summary"]["reason"] == price["reason"]
    assert body["summary"]["held_by"] == "price"


async def _written(
    system: System, document: str, *entries: tuple[str, dict[str, JsonValue]]
) -> None:
    """An invoice as the list reads it: its row and its events."""
    async with await AsyncConnection.connect(system.database.dsn) as connection:
        await connection.execute(
            "INSERT INTO invoices (document, received_on) VALUES (%s, '2026-12-02')", (document,)
        )
    for action, data in entries:
        event = Event(workflow_id=document, step=None, actor="system", action=action, data=data)
        await system.database.record(event)


async def test_the_list_shows_a_discrepant_invoice_as_itself(
    system: System, api: httpx.AsyncClient
) -> None:
    await _written(system, "d" * 64, ("finished", {"state": "discrepant", "reason": "twice"}))

    items = (await api.get("/api/invoices", params={"view": "discrepant"})).json()["items"]

    assert [(i["phase"], i["reason"]) for i in items] == [("discrepant", "twice")]
    assert await listed(api, "held") == []


async def test_the_list_says_since_when_and_who_has_a_case(
    system: System, api: httpx.AsyncClient
) -> None:
    await _written(system, "f" * 64, ("finished", {"state": "discrepant", "reason": "twice"}))
    taken = await api.put(f"/api/invoices/{'f' * 64}/holder", json={"held": True}, headers=CLAIRE)

    [item] = (await api.get("/api/invoices", params={"view": "discrepant"})).json()["items"]

    assert taken.status_code == 204
    assert (item["holder"], item["posting_state"]) == ("Claire", None)
    assert item["since"] > item["received_at"]


async def test_of_two_who_take_a_case_at_once_one_gets_it(system: System) -> None:
    await _written(system, "9" * 64, ("finished", {"state": "discrepant", "reason": "twice"}))
    dsn = system.database.dsn
    async with (
        await AsyncConnection.connect(dsn) as anna,
        await AsyncConnection.connect(dsn) as claire,
    ):
        # Anna's change is made and not committed: Claire's statement has to wait for its step.
        assert await cases.change(anna, "9" * 64, "Anna", held=True) is None
        second = asyncio.create_task(cases.change(claire, "9" * 64, "Claire", held=True))
        await asyncio.sleep(0.3)
        assert not second.done()
        await anna.commit()
        assert await second == "Anna"

    taken = [e for e in await views.events(dsn, "9" * 64) if e.action == "taken"]
    assert [e.actor for e in taken] == ["Anna"]


async def test_only_the_holder_gives_a_case_back(system: System, api: httpx.AsyncClient) -> None:
    await _written(system, "8" * 64, ("finished", {"state": "discrepant", "reason": "twice"}))
    path, anna = f"/api/invoices/{'8' * 64}/holder", {"X-User": "Anna"}

    async def ask(held: bool, who: dict[str, str]) -> tuple[int, str]:
        answered = await api.put(path, json={"held": held}, headers=who)
        return answered.status_code, answered.text

    assert await ask(True, CLAIRE) == (204, "")
    assert await ask(True, CLAIRE) == (204, "")
    assert await ask(True, anna) == (409, '{"detail":"Claire has this case"}')
    assert await ask(False, anna) == (409, '{"detail":"Claire has this case"}')
    assert await ask(False, CLAIRE) == (204, "")
    trail = await views.events(system.database.dsn, "8" * 64)
    assert [e.action for e in trail] == ["finished", "taken", "given back"]


async def test_a_waiting_invoice_says_that_the_certificate_does_not_fit(
    system: System, api: httpx.AsyncClient
) -> None:
    decision: dict[str, JsonValue] = {"threshold": None}
    certificate: list[JsonValue] = ["the code that decides differs"]
    await _written(
        system,
        "e" * 64,
        ("decided", {"decision": decision, "certificate": certificate}),
        ("asked", {"kind": "review", "question": 1, "reason": "the checks hold the invoice"}),
    )
    # Without its workflow the list would call it gone.
    row = await views.summary(system.database.dsn, "", "e" * 64)

    assert row is not None
    assert row.summary().reason == (
        "no threshold is certified for this software: the code that decides differs"
    )


async def test_a_cancelled_workflow_waiting_for_the_ledger_still_asks(
    system: System, api: httpx.AsyncClient
) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        invoice = await upload(system, api)
        await until(api, invoice, "reconciling")
        await system.client.get_workflow_handle(invoice).cancel()
        body = await until(api, invoice, "unresolved")

        assert (body["attempt"], body["summary"]["reason"] != "") == (1, True)
        open_day = system.erp.close_day()
        resolved = await api.post(
            f"/api/invoices/{invoice}/resolve",
            json={"attempt": 1, "day": open_day.isoformat(), "reason": "not there"},
            headers=CLAIRE,
        )
        assert resolved.status_code == 200, resolved.text
        ended = await until(api, invoice, "gone")

    assert (ended["posting"]["state"], ended["posting"]["label"]) == ("void", "not sent")


async def test_a_posted_invoice_is_listed_and_shows_its_trail(
    system: System, api: httpx.AsyncClient
) -> None:
    async with system.worker():
        invoice = await upload(system, api)
        body = await until(api, invoice, "posted")

    assert await listed(api, "posted") == [invoice]
    assert await listed(api, "review") == []
    summary = body["summary"]
    assert summary["reference"] == REFERENCE
    assert (summary["number"], summary["total"]) == ("FA-2026-101", "14.40")
    assert body["posting"]["state"] == "confirmed"
    assert sorted(check["name"] for check in body["checks"]) == sorted(CheckName)
    actions = [event["action"] for event in body["events"]]
    assert actions.index("ready -> dispatched") < actions.index("dispatched -> confirmed")
    assert actions[-1] == "finished"
    ledger = await api.get("/api/ledger", params={"reference": REFERENCE})
    assert [e["invoice_number"] for e in ledger.json()["entries"]] == ["FA-2026-101"]


async def test_review_corrects_and_posts(system: System, api: httpx.AsyncClient) -> None:
    async with system.worker():
        invoice = await upload(system, api, recorded=held())
        body = await until(api, invoice, "awaiting_review")
        assert await listed(api, "review") == [invoice]
        assert body["summary"]["reason"] == "recorded"  # the sentence of the failed check

        response = await api.post(
            f"/api/invoices/{invoice}/review",
            json={
                "question": body["question"],
                "approve": True,
                "reason": "the price was agreed",
                "corrections": {"number": "FA-2026-999"},
            },
            headers=CLAIRE,
        )
        assert response.status_code == 204, response.text
        body = await until(api, invoice, "posted")

    assert body["values"]["number"] == "FA-2026-999"
    assert body["summary"]["approved_by"] == "Claire"
    assert body["posting"]["request"]["invoice_number"] == "FA-2026-999"
    assert "Claire" in [e["actor"] for e in body["events"] if e["action"] == "approved"]


async def test_a_refused_review_is_409_with_its_sentence(
    system: System, api: httpx.AsyncClient
) -> None:
    async with system.worker():
        invoice = await upload(system, api, recorded=held())
        body = await until(api, invoice, "awaiting_review")

        response = await api.post(
            f"/api/invoices/{invoice}/review",
            json={"question": body["question"] + 1, "approve": True, "reason": "yes"},
            headers=CLAIRE,
        )

        assert response.status_code == 409
        assert "read it again" in response.json()["detail"]
        nameless = await api.post(
            f"/api/invoices/{invoice}/review",
            json={"question": body["question"], "approve": True, "reason": "yes"},
        )
        assert nameless.status_code == 422
        assert isinstance(nameless.json()["detail"], str)


async def test_a_review_without_a_worker_says_to_read_again(
    system: System, api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("services.api.app.ANSWER_WITHIN", timedelta(seconds=2))
    async with system.worker():
        invoice = await upload(system, api, recorded=held())
        body = await until(api, invoice, "awaiting_review")

    response = await api.post(
        f"/api/invoices/{invoice}/review",
        json={"question": body["question"], "approve": False, "reason": "no"},
        headers=CLAIRE,
    )

    assert response.status_code == 503
    assert "read the invoice" in response.json()["detail"]


async def test_an_unknown_posting_is_resolved_on_the_ledger(
    system: System, api: httpx.AsyncClient
) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        invoice = await upload(system, api)
        body = await until(api, invoice, "unresolved")
        assert await listed(api, "unresolved") == [invoice]
        open_day = system.erp.close_day()

        early = await api.post(
            f"/api/invoices/{invoice}/resolve",
            json={"attempt": body["attempt"], "day": "2000-01-01", "reason": "looked"},
            headers=CLAIRE,
        )
        assert early.status_code == 409
        assert "cannot show" in early.json()["detail"]

        resolved = await api.post(
            f"/api/invoices/{invoice}/resolve",
            json={"attempt": body["attempt"], "day": open_day.isoformat(), "reason": "not there"},
            headers=CLAIRE,
        )
        assert resolved.json() == {"state": "ready"}
        await until(api, invoice, "posted")

    assert len(system.erp.ledger(REFERENCE)) == 1


def calibration(path: Path, software: Release | None = None) -> None:
    entries = [
        Certificate(stop=stop, start=0, threshold=threshold, steps=(), sample_size=100)
        for stop, threshold in zip(STOPS, (None, 1, 2), strict=True)
    ]
    body = ",".join(entry.model_dump_json() for entry in entries)
    made_for = (software or worker.installed()).model_dump_json()
    path.write_text(f'{{"release": {made_for}, "certificates": [{body}]}}')


async def test_settings_refuse_an_uncertified_stop(
    system: System, api: httpx.AsyncClient, tmp_path: Path
) -> None:
    calibration(tmp_path / "calibration.json")

    stops = (await api.get("/api/settings")).json()["stops"]
    assert [(s["alpha"], s["available"]) for s in stops] == [
        ("0.01", False),
        ("0.02", True),
        ("0.05", True),
    ]
    assert "certified no threshold" in stops[0]["reason"]
    for alpha in ("0.01", "0.03"):
        refused = await api.put("/api/settings", json={"stop": alpha}, headers=CLAIRE)
        assert refused.status_code == 409

    changed = await api.put(
        "/api/settings", json={"stop": "0.05", "kill_switch": True}, headers=CLAIRE
    )

    assert (changed.json()["stop"], changed.json()["kill_switch"]) == ("0.05", True)
    actors = {(e.action, e.actor) for e in await system.database.events("settings")}
    assert {("dial changed", "Claire"), ("kill switch changed", "Claire")} <= actors


async def test_settings_refuse_automatic_without_a_certificate_for_this_software(
    system: System, api: httpx.AsyncClient, tmp_path: Path
) -> None:
    other = worker.installed().model_copy(update={"code": "other"})
    calibration(tmp_path / "calibration.json", other)
    says = "no threshold is certified for this software: the code that decides differs"
    await system.database.set_mode(Mode.SHADOW, "test")

    shown = (await api.get("/api/settings")).json()
    refused = await api.put(
        "/api/settings", json={"mode": "automatic", "kill_switch": True}, headers=CLAIRE
    )

    assert (shown["valid"], shown["differences"]) == (False, ["the code that decides differs"])
    assert {(s["available"], s["reason"]) for s in shown["stops"]} == {(False, says)}
    assert (refused.status_code, refused.json()["detail"]) == (409, says)
    after = await system.database.settings()
    assert (after.mode, after.kill_switch) == (Mode.SHADOW, False)

    calibration(tmp_path / "calibration.json")
    changed = await api.put("/api/settings", json={"mode": "automatic"}, headers=CLAIRE)
    assert (changed.json()["mode"], changed.json()["valid"]) == ("automatic", True)


@pytest.fixture
async def served(system: System, tmp_path: Path) -> AsyncIterator[str]:
    """A real server: the test transport would wait for the end of a stream."""
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(context(system, tmp_path)),
            host="127.0.0.1",
            port=0,
            log_level="warning",
            timeout_graceful_shutdown=1,
        )
    )
    task = asyncio.create_task(server.serve())
    async with asyncio.timeout(20):
        while not server.started:
            await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    await task


async def test_stream_survives_a_worker_restart(system: System, served: str) -> None:
    seen: list[str] = []

    async def read_until(lines: AsyncIterator[str], action: str) -> None:
        async with asyncio.timeout(90):
            async for line in lines:
                if line.startswith("data: "):
                    seen.append(json.loads(line.removeprefix("data: "))["action"])
                    if seen[-1] == action:
                        return

    async with httpx.AsyncClient(base_url=served, timeout=60, trust_env=False) as api:
        async with system.worker():
            invoice = await upload(system, api, recorded=held())
            body = await until(api, invoice, "awaiting_review")
        async with api.stream("GET", f"/api/invoices/{invoice}/stream") as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            lines = response.aiter_lines()
            await read_until(lines, "asked")
            async with system.worker():
                await api.post(
                    f"/api/invoices/{invoice}/review",
                    json={"question": body["question"], "approve": False, "reason": "wrong"},
                    headers=CLAIRE,
                )
                await read_until(lines, "finished")

    assert seen.index("asked") < seen.index("rejected") < seen.index("finished")
    assert len([a for a in seen if a == "received"]) == 1


async def test_a_cancelled_workflow_shows_as_gone(system: System, api: httpx.AsyncClient) -> None:
    async with system.worker():
        invoice = await upload(system, api, recorded=held())
        await until(api, invoice, "awaiting_review")
        await system.client.get_workflow_handle(invoice).terminate("test")

        body = await until(api, invoice, "gone")
        assert body["question"] is None
        items = (await api.get("/api/invoices", params={"view": "review"})).json()["items"]
        assert [item["phase"] for item in items] == ["gone"]

        again = await upload(system, api, recorded=held())
        assert again == invoice
        await until(api, invoice, "awaiting_review")


async def test_the_list_comes_in_pages_newest_first(system: System, api: httpx.AsyncClient) -> None:
    ids = [await upload(system, api, content=f"invoice {i}".encode()) for i in range(3)]

    first = (await api.get("/api/invoices", params={"limit": 2})).json()
    second = (
        await api.get("/api/invoices", params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()

    assert [i["id"] for i in first["items"] + second["items"]] == ids[::-1]
    assert second["next_cursor"] is None
    bad = await api.get("/api/invoices", params={"cursor": "x"})
    assert bad.status_code == 422


def pdf(title: str) -> bytes:
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=(300, 200))
    canvas.setTitle(title)
    canvas.drawString(20, 100, "FA-2026-101")
    canvas.save()
    return out.getvalue()


async def test_pages_are_images_with_their_size_in_points(
    system: System, api: httpx.AsyncClient
) -> None:
    seen = Evidence(
        source=EvidenceSource.PDF_TEXT,
        text="FA-2026-101",
        page=1,
        bbox=BBox(x0=20, y0=90, x1=90, y1=102),
    )
    doc = invoice_doc().model_copy(update={"number": Field(value="FA-2026-101", evidence=(seen,))})
    result = checks(price=CheckStatus.FAILED)
    result = tuple(
        c.model_copy(update={"fields": ("number",)}) if c.name.value == "price" else c
        for c in result
    )
    async with system.worker():
        invoice = await upload(
            system,
            api,
            content=pdf(system.task_queue),
            recorded=Recorded(supplier_id="F001", page=doc, checks=result),
        )
        body = await until(api, invoice, "awaiting_review")

    assert body["pages"] == [{"width": 300.0, "height": 200.0}]
    price = next(c for c in body["checks"] if c["name"] == "price")
    assert price["evidence"][0]["bbox"] == {"x0": 20.0, "y0": 90.0, "x1": 90.0, "y1": 102.0}
    image = await api.get(f"/api/invoices/{invoice}/pages/1.png")
    assert image.headers["content-type"] == "image/png"
    assert image.content.startswith(b"\x89PNG")
    assert int.from_bytes(image.content[16:20]) == 625  # 300 pt at 150 dpi
    assert (await api.get(f"/api/invoices/{invoice}/pages/2.png")).status_code == 404


async def test_errors_are_json_without_paths(system: System, tmp_path: Path) -> None:
    broken = context(system, tmp_path)
    (tmp_path / "calibration.json").mkdir()  # reading it fails with an error that names the path
    async with http(broken) as api:
        failed = await api.get("/api/settings")
        unknown = await api.get("/api/invoices/" + "0" * 64)
        large = await api.post(
            "/api/invoices", content=b"x", headers={"content-length": str(MAX_BODY + 1)} | CLAIRE
        )

    assert (failed.status_code, failed.json()) == (500, {"detail": "internal error"})
    assert (unknown.status_code, unknown.json()) == (404, {"detail": "no such invoice"})
    assert large.status_code == 413
    assert str(tmp_path) not in failed.text


async def test_the_committed_openapi_document_is_current() -> None:
    committed = (ROOT / "ui" / "openapi.json").read_text()
    assert committed == await openapi_document(), "python -m services.api.schema > ui/openapi.json"
