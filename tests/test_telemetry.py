"""Traces and metrics: off unless asked for, never in the way, never with invoice content."""

import asyncio
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import ClassVar

import anthropic
import httpx
import pytest
import uvicorn
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from fastapi import FastAPI, Request
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind
from temporalio.client import Interceptor as ClientInterceptor
from temporalio.client import WorkflowHistory
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Interceptor, Replayer

from bap import telemetry
from bap.contracts import CheckName, FinalState
from bap.erp_client import world_to_erp
from bap.extract.arms import HAIKU
from bap.workflow.models import Phase
from bap.workflow.posting import reference_for
from bap.workflow.probes import Point
from bap.workflow.worker import connect
from bap.workflow.workflow import InvoiceWorkflow
from services.api.app import create_app
from services.api.context import Context
from services.api.gauges import watch
from services.erp.app import Settings as ErpSettings
from services.erp.app import create_app as create_erp
from services.gateway.app import Settings as GatewaySettings
from services.gateway.app import create_app as create_gateway
from services.gateway.recordings import Recordings

sys.path.append(str(Path(__file__).parent / "workflow"))
from workflow_harness import (
    HISTORIES,
    TEMPORAL,
    RealChecks,
    System,
    database_schema,
    full_doc,
    running_system,
    world,
)

NUMBER = "FA-2026-101"
IBAN = "FR1420041010050500013M02606"
FILE_NAME = "Visserie Durand FA-2026-101.pdf"
BOOKED_AS = reference_for("F001|FA2026101|EUR|21.6")
# Everything of the uploaded invoice (``full_doc``) and of the posting made from it.
CONTENT = (
    "Visserie Durand",
    "Atelier Martin",
    "732829320",
    "552100554",
    "F001",
    NUMBER,
    "FA2026101",
    IBAN,
    BOOKED_AS,
    "CDE-1",
    "VIS-8",
    "Vis inox",
    "0.12",
    "18.00",
    "3.60",
    "21.60",
    "21.6",
    FILE_NAME,
    ".pdf",
)


@pytest.fixture(autouse=True)
def _stopped() -> Iterator[None]:
    yield
    telemetry.shutdown()


def test_nothing_starts_without_an_endpoint() -> None:
    """In a process of its own: this one has the SDK loaded."""
    code = """
import sys, threading
from bap import telemetry
import bap.workflow.worker, services.api.app, services.api.gauges
import services.erp.app, services.gateway.app
telemetry.start("worker", env={})
assert telemetry.interceptors() == []
telemetry.shutdown()
loaded = [m for m in sys.modules if m.startswith(
    ("opentelemetry.sdk", "opentelemetry.exporter", "opentelemetry.instrumentation"))]
assert not loaded, loaded
assert threading.active_count() == 1, threading.enumerate()
"""
    subprocess.run([sys.executable, "-c", code], check=True, cwd=Path(__file__).parents[1])  # noqa: S603


@pytest.mark.services
async def test_a_dead_collector_never_delays_or_fails_an_invoice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It takes the connection and never answers, which is worse than a refusal."""
    with socket.socket() as collector:
        collector.bind(("127.0.0.1", 0))
        collector.listen(64)
        endpoint = f"http://127.0.0.1:{collector.getsockname()[1]}"
        monkeypatch.setenv(telemetry.ENDPOINT, endpoint)
        monkeypatch.setenv("OTEL_METRIC_EXPORT_INTERVAL", "200")
        monkeypatch.setenv("OTEL_BSP_SCHEDULE_DELAY", "100")
        # An export that the invoice waited for would hold it for a minute, at its first span.
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "60")
        telemetry.start("worker")
        async with running_system(tmp_path) as system, system.worker():
            began = time.monotonic()
            handle = await system.start(system.invoice())
            result = await handle.result()
            took = time.monotonic() - began
            assert system.sent() == 1
        assert result.state is FinalState.POSTED
        assert took < 45
        collector.settimeout(1)
        collector.accept()[0].close()  # it was tried
        began = time.monotonic()
        telemetry.shutdown()
        assert time.monotonic() - began < telemetry.FLUSH_WITHIN + 1


@asynccontextmanager
async def _serving(app: object) -> AsyncIterator[str]:
    """In this process, so that its spans reach the same exporter."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=1))
    running = asyncio.create_task(server.serve(sockets=[listener]))
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        await running


async def test_requests_on_one_connection_are_traces_of_their_own() -> None:
    """A server resumes reading from inside a request, and its context would stay."""
    spans = InMemorySpanExporter()
    telemetry.start("test", spans=spans, metrics=InMemoryMetricReader(), clients=False)
    app = FastAPI()

    async def take(request: Request) -> None:
        await request.body()

    app.post("/api/thing")(take)
    telemetry.instrument_app(app)
    async with _serving(app) as url, httpx.AsyncClient(base_url=url, trust_env=False) as client:
        # Larger than what uvicorn buffers: it pauses and resumes the reading.
        for _ in range(3):
            (await client.post("/api/thing", content=b"x" * 300_000)).raise_for_status()
    served = spans.get_finished_spans()
    assert [(s.kind, s.parent) for s in served] == [(SpanKind.SERVER, None)] * 3
    assert len({s.context.trace_id for s in served}) == 3


class _Erp:
    def __init__(self, url: str) -> None:
        self.url = url


class _AsksAModel(RealChecks):
    """Recorded reading that also sends the invoice to the gateway, with the worker's client."""

    model: anthropic.Anthropic
    params: ClassVar[MessageCreateParamsNonStreaming]

    async def verify_bindings(self, document, xml, page):
        await asyncio.to_thread(self.model.messages.create, **self.params)
        return await super().verify_bindings(document, xml, page)


def _exported(spans: list[ReadableSpan], reader: InMemoryMetricReader) -> str:
    """Every name, attribute, event and message that left, without ids and times."""
    said: list[object] = []
    for span in spans:
        said += [span.name, dict(span.attributes or {}), dict(span.resource.attributes)]
        said += [span.status.description, span.instrumentation_scope.name]
        said += [(event.name, dict(event.attributes or {})) for event in span.events]
        said += [dict(link.attributes or {}) for link in span.links]
    data = reader.get_metrics_data()
    assert data is not None
    for resource in data.resource_metrics:
        said.append(dict(resource.resource.attributes))
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                said += [metric.name, metric.description]
                for point in metric.data.data_points:
                    said.append(dict(point.attributes or {}))
                    said += [e.filtered_attributes for e in point.exemplars]
    return repr(said)


def _values(reader: InMemoryMetricReader, name: str) -> dict[tuple[str, ...], float]:
    data = reader.get_metrics_data()
    assert data is not None
    return {
        tuple(str(v) for _, v in sorted((point.attributes or {}).items())): getattr(
            point, "value", getattr(point, "count", None)
        )
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == name
        for point in metric.data.data_points
    }


@pytest.mark.services
async def test_one_trace_per_invoice_and_no_invoice_content_leaves(tmp_path: Path) -> None:
    """Upload, reading, a call to a model, a failure that names the invoice, a posting whose
    response the ERP loses, and its reconciliation.
    """
    spans, reader = InMemorySpanExporter(), InMemoryMetricReader()
    telemetry.start("test", spans=spans, metrics=reader)

    params: MessageCreateParamsNonStreaming = {
        "model": HAIKU,
        "max_tokens": 100,
        "messages": [{"role": "user", "content": f"Visserie Durand {NUMBER} {IBAN} 21.60"}],
    }
    recordings = tmp_path / "recordings"
    usage = {"input_tokens": 70, "output_tokens": 9}
    answer = {"id": "msg_1", "type": "message", "role": "assistant", "model": HAIKU}
    answer |= {"content": [], "stop_reason": "end_turn", "stop_sequence": None, "usage": usage}
    Recordings(recordings).save(dict(params), 0, answer)
    gateway = create_gateway(
        GatewaySettings(
            mode="replay",
            ledger=tmp_path / "spend.sqlite3",
            recordings=recordings,
            key_file=tmp_path / "no-key",
        )
    )
    erp_app = create_erp(ErpSettings(db=tmp_path / "erp.sqlite3", admin=True, commit_delay=1.0))

    failed_once: list[str] = []

    async def fail_once(point: str) -> None:
        if point == Point.MATCH_AFTER and not failed_once:
            failed_once.append(point)
            raise RuntimeError(f"cannot match {NUMBER} of Visserie Durand, {IBAN}, 21.60 EUR")

    async with (
        _serving(erp_app) as erp_url,
        _serving(gateway) as gateway_url,
        database_schema() as database,
    ):
        client = await connect(TEMPORAL, identity="bap-test")
        system = System(tmp_path, database, _Erp(erp_url), client)
        steps = _AsksAModel(system.recorded)
        steps.model = anthropic.Anthropic(base_url=gateway_url, api_key="unused")
        steps.params, system.steps = params, steps
        context = Context(
            database=database,
            documents=system.documents,
            temporal=client,
            task_queue=system.task_queue,
            erp_url=erp_url,
            calibration=tmp_path / "no-calibration.json",
            page_cache=tmp_path / "pages",
            allowed_hosts=("api",),
        )
        watch(context)
        # The hash of the file names the workflow: with the same file, a run that was killed
        # would leave one that the next run waits for.
        content = f"{FILE_NAME} Visserie Durand {NUMBER} {IBAN} 21.60 {uuid.uuid4()}".encode()
        system.invoice(doc=full_doc(), content=content)
        fault = {"reference": BOOKED_AS, "kind": "late_commit", "delay": 0.5}
        async with httpx.AsyncClient(base_url=erp_url, trust_env=False) as erp:
            (await erp.post("/admin/load", json=world_to_erp(world()))).raise_for_status()
            (await erp.post("/admin/faults", json=fault)).raise_for_status()
        api = httpx.ASGITransport(app=create_app(context))
        try:
            async with system.worker(fail_once):
                async with httpx.AsyncClient(transport=api, base_url="http://api") as browser:
                    uploaded = await browser.post(
                        "/api/invoices",
                        files={"file": (FILE_NAME, content)},
                        data={"received_on": "2026-12-02"},
                        headers={"X-User": "claire"},
                    )
                document = uploaded.raise_for_status().json()["id"]
                handle = client.get_workflow_handle(document)
                result = await handle.result()
                traced_history = await handle.fetch_history()
        finally:
            await system.terminate_unfinished()
        assert result["state"] == "posted", result
        exported = spans.get_finished_spans()
        said = _exported(list(exported), reader)

        assert failed_once
        assert [value for value in CONTENT if value in said] == []

        [upload] = [s for s in exported if s.name == "POST /api/invoices"]
        trace = [s for s in exported if s.context.trace_id == upload.context.trace_id]
        ours = [s for s in exported if (s.attributes or {}).get("temporalWorkflowID") == document]
        assert ours
        assert all(s in trace for s in ours)
        found = {(s.name, s.kind) for s in trace}
        assert {
            ("StartWorkflow:InvoiceWorkflow", SpanKind.CLIENT),
            ("RunWorkflow:InvoiceWorkflow", SpanKind.SERVER),
            ("RunActivity:dispatch", SpanKind.SERVER),
            ("RunActivity:reconcile", SpanKind.SERVER),
            ("CompleteWorkflow:InvoiceWorkflow", SpanKind.INTERNAL),
            ("POST /api/ecritures", SpanKind.CLIENT),
            ("POST /api/ecritures", SpanKind.SERVER),
            ("GET /api/ecritures", SpanKind.SERVER),
            ("GET /api/tiers", SpanKind.SERVER),
            ("POST /v1/messages", SpanKind.CLIENT),
            ("POST /v1/messages", SpanKind.SERVER),
        } <= found, sorted(found, key=str)
        # Every server span hangs under the call that reached it.
        ids = {s.context.span_id for s in trace}
        assert all(s.parent and s.parent.span_id in ids for s in trace if s is not upload)
        failures = [s for s in trace if (s.attributes or {}).get("error.type") == "RuntimeError"]
        assert {s.name for s in failures} == {"RunActivity:match"}

        # A history with trace headers replays with telemetry on and off, and says nothing.
        spans.clear()
        await _replay(traced_history, telemetry.interceptors())
        await _replay(traced_history, [])
        assert spans.get_finished_spans() == ()

        assert _values(reader, "bap.invoices")[("nobody", "posted")] == 1
        assert _values(reader, "bap.dispatches")[("unknown",)] == 1
        assert _values(reader, "bap.reconciliations")[("confirmed",)] == 1
        assert _values(reader, "bap.reconciliation.duration")[("confirmed",)] == 1
        assert sum(_values(reader, "bap.checks").values()) == len(CheckName)
        assert _values(reader, "bap.model.calls")[(HAIKU, "replayed")] == 1
        assert _values(reader, "bap.model.cost")[(HAIKU, "replayed")] > 0
        assert _values(reader, "bap.gateway.cap.remaining")[()] == 40


async def _replay(history: WorkflowHistory, interceptors: list[ClientInterceptor]) -> None:
    replayer = Replayer(
        workflows=[InvoiceWorkflow],
        data_converter=pydantic_data_converter,
        interceptors=[i for i in interceptors if isinstance(i, Interceptor)],
        debug_mode=True,
    )
    await replayer.replay_workflow(history)


async def test_every_recorded_history_replays_with_telemetry_on() -> None:
    """``workflow/test_replay.py`` replays them with telemetry off."""
    spans = InMemorySpanExporter()
    telemetry.start("test", spans=spans, metrics=InMemoryMetricReader())
    files = sorted(HISTORIES.glob("*.json"))
    assert len(files) >= 24
    for file in files:
        history = WorkflowHistory.from_json(f"invoice-{file.stem}", file.read_text())
        await _replay(history, telemetry.interceptors())
    assert spans.get_finished_spans() == ()


@pytest.mark.services
async def test_the_gauges_say_what_is_open_now_also_after_a_restart(tmp_path: Path) -> None:
    async with running_system(tmp_path) as system, system.worker():
        await system.database.set_kill_switch(True, "test")
        invoice = system.invoice()
        async with system.database._transaction() as connection:
            await connection.execute(
                "INSERT INTO invoices (document, received_on) VALUES (%s, %s)",
                (invoice.document, invoice.received_on),
            )
        await system.until(await system.start(invoice, invoice.document), Phase.AWAITING_REVIEW)

        # Telemetry starts after all of this has happened.
        reader = InMemoryMetricReader()
        telemetry.start("api", metrics=reader)
        watch(
            Context(
                database=system.database,
                documents=system.documents,
                temporal=system.client,
                task_queue=system.task_queue,
                erp_url=system.erp.url,
                calibration=tmp_path / "no-calibration.json",
                page_cache=tmp_path / "pages",
            )
        )
        assert _values(reader, "bap.invoices.waiting")[("awaiting_review",)] == 1
        assert _values(reader, "bap.invoices.waiting")[("unresolved",)] == 0
        assert _values(reader, "bap.invoices.waiting.age")[("awaiting_review",)] > 0
        assert _values(reader, "bap.kill_switch")[()] == 1
        assert _values(reader, "bap.mode")[("automatic",)] == 1
        assert _values(reader, "bap.certificate.valid")[()] == 0
        assert _values(reader, "bap.postings.open")[("unresolved",)] == 0
        assert _values(reader, "bap.postings.unresolved.age")[()] == 0
