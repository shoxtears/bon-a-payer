"""Traces and metrics over OTLP. See ``docs/OBSERVABILITY.md``.

Without ``OTEL_EXPORTER_OTLP_ENDPOINT``, ``start`` does nothing: no SDK is imported, no
interceptor is added, and every other function here returns at once.

No content of an invoice may leave the process. Exception messages and URLs carry it, so every
span passes ``_Scrubbed``, which keeps only the attributes named in ``KEPT``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import uuid
import warnings
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from temporalio import activity
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from bap.contracts import CheckName, CheckStatus, FinalState, PostingState

if TYPE_CHECKING:
    from fastapi import FastAPI
    from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
    from opentelemetry.metrics import Counter, Histogram, Meter
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import MetricReader
    from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
    from opentelemetry.sdk.trace.export import SpanExporter
    from starlette.types import ASGIApp
    from temporalio.client import Interceptor as ClientInterceptor

    from bap.db.store import Database

ENDPOINT = "OTEL_EXPORTER_OTLP_ENDPOINT"
COUNT_WITHIN = 2.0
"""Seconds. For what a counter reads from the database after its activity."""
FLUSH_WITHIN = 3.0
"""Seconds that a stop waits for the exports. They run on their own threads until then."""
SPAN_DELAY_MS = 1000
"""A process that is killed loses the spans of this last stretch."""

KEPT = frozenset(
    {
        # ids that Temporal or we make
        "temporalWorkflowID",
        "temporalRunID",
        "temporalActivityID",
        "temporalActivityType",
        "temporalUpdateID",
        # HTTP, without URL, host name or headers
        "http.method",
        "http.request.method",
        "http.status_code",
        "http.response.status_code",
        "http.route",
        "net.peer.port",
        "server.port",
        # ours
        "bap.step",
        "bap.attempt",
        "bap.posting.state",
        "bap.posting.attempt",
        "bap.checks.failed",
        "bap.model",
        "bap.outcome",
        "bap.tokens.input",
        "bap.tokens.output",
    }
)
OUTCOMES = {
    PostingState.CONFIRMED: "confirmed",
    PostingState.REJECTED: "rejected",
    PostingState.DISPATCHED: "unknown",
    PostingState.VOID: "not_sent",
}
"""What a dispatch came to, by the state of the row after it."""

Read = Callable[[], Iterable[tuple[dict[str, str], float]]]
"""Returns attributes and value, once per series."""
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Instruments:
    invoices: Counter
    checks: Counter
    dispatches: Counter
    reconciliations: Counter
    reconciliation_time: Histogram
    model_calls: Counter
    model_cost: Counter
    model_tokens: Counter


@dataclass(frozen=True)
class _Running:
    tracers: TracerProvider
    meters: MeterProvider
    meter: Meter
    instruments: _Instruments


_running: _Running | None = None


def start(
    service: str,
    *,
    env: Mapping[str, str] = os.environ,
    clients: bool = True,
    spans: SpanExporter | None = None,
    metrics: MetricReader | None = None,
) -> None:
    """Start to export as ``bap-<service>``, if an endpoint is set. The exporters read the
    standard ``OTEL_*`` variables. ``spans`` and ``metrics`` replace them in a test.

    ``clients``: trace the HTTP calls of this process and send ``traceparent`` with them.
    """
    global _running
    if _running is not None or not (env.get(ENDPOINT) or spans or metrics):
        return
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    resource = Resource.create(
        {"service.name": f"bap-{service}", "service.instance.id": uuid.uuid4().hex}
    )
    tracers = TracerProvider(resource=resource, shutdown_on_exit=False)
    if spans is None:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

        exporter = _scrubbed(OTLPSpanExporter())
        delay = None if env.get("OTEL_BSP_SCHEDULE_DELAY") else SPAN_DELAY_MS
        tracers.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=delay))
    else:
        tracers.add_span_processor(SimpleSpanProcessor(_scrubbed(spans)))
    if metrics is None:
        from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

        metrics = PeriodicExportingMetricReader(OTLPMetricExporter())
    meters = MeterProvider(resource=resource, metric_readers=[metrics], shutdown_on_exit=False)
    meter = meters.get_meter("bap")
    _running = _Running(tracers, meters, meter, _instruments(meter))
    if clients:
        from opentelemetry.metrics import NoOpMeterProvider

        for client in _http_instrumentors():
            client.instrument(tracer_provider=tracers, meter_provider=NoOpMeterProvider())


def _http_instrumentors() -> list[BaseInstrumentor]:
    """Our calls go through ``httpx``; the Anthropic SDK sends through ``httpx2``."""
    from opentelemetry.instrumentation.httpx import (
        HTTPX2ClientInstrumentor,
        HTTPXClientInstrumentor,
    )

    return [HTTPXClientInstrumentor(), HTTPX2ClientInstrumentor()]


def shutdown() -> None:
    """Send what is buffered, and give up after ``FLUSH_WITHIN`` seconds."""
    global _running
    running, _running = _running, None
    if running is None:
        return
    for client in _http_instrumentors():
        if client.is_instrumented_by_opentelemetry:
            client.uninstrument()

    def flush() -> None:
        running.tracers.shutdown()
        running.meters.shutdown(timeout_millis=FLUSH_WITHIN * 1000)

    thread = threading.Thread(target=flush, daemon=True)
    thread.start()
    thread.join(FLUSH_WITHIN)


def instrument_app(app: FastAPI) -> None:
    """A span for every request but the health check, continuing the caller's ``traceparent``."""
    if _running is None:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.metrics import NoOpMeterProvider

    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=_running.tracers,
        meter_provider=NoOpMeterProvider(),
        excluded_urls="healthz",
        exclude_spans=["receive", "send"],
    )
    _from_an_empty_context(app)


def _from_an_empty_context(app: FastAPI) -> None:
    """Outside the instrumentation: uvicorn can resume reading a connection from inside a
    request, and the next request on it would then start inside that one's span.
    """
    from opentelemetry import context
    from starlette.types import Receive, Scope, Send

    build = app.build_middleware_stack

    def build_apart() -> ASGIApp:
        inner = build()

        async def serve(scope: Scope, receive: Receive, send: Send) -> None:
            token = context.attach(context.Context())
            try:
                await inner(scope, receive, send)
            finally:
                context.detach(token)

        return serve

    app.build_middleware_stack = build_apart


def interceptors() -> list[ClientInterceptor]:
    """For ``Client.connect``: a worker made with that client uses them too.

    Temporal's ``TracingInterceptor`` and not the newer plugin: it ends each span of a workflow
    at once, so the trace of an invoice that waits for days can be read while it waits.
    """
    if _running is None:
        return []
    with warnings.catch_warnings():
        # The package also imports its log provider, on a module that OpenTelemetry deprecated.
        warnings.filterwarnings("ignore", "The opentelemetry._logs", DeprecationWarning)
        from temporalio.contrib.opentelemetry import TracingInterceptor

    return [TracingInterceptor(_running.tracers.get_tracer("bap"))]


def activity_interceptors(database: Database) -> list[Interceptor]:
    """For the worker: counts what its activities report and names it on their spans."""
    if _running is None:
        return []
    _zero(_running.instruments)
    # The zeros leave now, not with the first events. On a thread: the collector may be away.
    threading.Thread(target=_running.meters.force_flush, daemon=True).start()
    return [_Counting(database, _running.instruments)]


def gauge(name: str, unit: str, description: str, read: Read) -> None:
    """``read`` is called on the export thread at each export."""
    if _running is None:
        return
    from opentelemetry.metrics import CallbackOptions, Observation

    def observe(_: CallbackOptions) -> Iterable[Observation]:
        try:
            return [Observation(value, attributes) for attributes, value in read()]
        except Exception as error:
            log.warning("telemetry: could not read %s: %s", name, type(error).__name__)
            return []

    _running.meter.create_observable_gauge(name, [observe], unit, description)


def model_call(
    model: str,
    outcome: str,
    *,
    usd: float = 0.0,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """One call that the gateway answered, on the span of its request."""
    if _running is None:
        return
    from opentelemetry import trace

    attributes = {"bap.model": model, "bap.outcome": outcome}
    trace.get_current_span().set_attributes(
        attributes | {"bap.tokens.input": input_tokens, "bap.tokens.output": output_tokens}
    )
    labels = {"model": model, "outcome": outcome}
    instruments = _running.instruments
    instruments.model_calls.add(1, labels)
    instruments.model_cost.add(usd, labels)
    instruments.model_tokens.add(input_tokens, labels | {"direction": "input"})
    instruments.model_tokens.add(output_tokens, labels | {"direction": "output"})


# --- counting ------------------------------------------------------------------------------------


def _instruments(meter: Meter) -> _Instruments:
    return _Instruments(
        invoices=meter.create_counter("bap.invoices", description="Runs that ended, by state"),
        checks=meter.create_counter("bap.checks", description="Checks at the decision"),
        dispatches=meter.create_counter("bap.dispatches", description="Attempts to send"),
        reconciliations=meter.create_counter(
            "bap.reconciliations", description="Unknown outcomes that a search settled or gave up"
        ),
        reconciliation_time=meter.create_histogram(
            "bap.reconciliation.duration",
            "s",
            "From the dispatch to the end of its reconciliation",
            explicit_bucket_boundaries_advisory=[1, 5, 15, 30, 60, 120, 300, 900, 3600],
        ),
        model_calls=meter.create_counter("bap.model.calls", description="Calls to the gateway"),
        model_cost=meter.create_counter(
            "bap.model.cost", "USD", "Billed, or at list price for a replayed call"
        ),
        model_tokens=meter.create_counter("bap.model.tokens", description="Tokens of the calls"),
    )


def _zero(instruments: _Instruments) -> None:
    """Every series exists from the start, so that its first event shows as an increase."""
    for state in FinalState:
        for approval in ("nobody", "person"):
            instruments.invoices.add(0, {"state": state.value, "approved_by": approval})
    for check in CheckName:
        for result in CheckStatus:
            instruments.checks.add(0, {"check": check.value, "result": result.value})
    for outcome in OUTCOMES.values():
        instruments.dispatches.add(0, {"outcome": outcome})
    for state in (PostingState.CONFIRMED, PostingState.UNRESOLVED):
        instruments.reconciliations.add(0, {"outcome": state.value})


class _Counting(Interceptor):
    def __init__(self, database: Database, instruments: _Instruments) -> None:
        self.database = database
        self.instruments = instruments

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _Counted(next, self)


class _Counted(ActivityInboundInterceptor):
    def __init__(self, next: ActivityInboundInterceptor, root: _Counting) -> None:
        super().__init__(next)
        self.root = root

    async def execute_activity(self, input: ExecuteActivityInput) -> object:
        from opentelemetry import trace

        info = activity.info()
        trace.get_current_span().set_attributes(
            {"bap.step": info.activity_type, "bap.attempt": info.attempt}
        )
        result: object = await super().execute_activity(input)
        # The activity is done. Nothing below may fail it or keep it waiting.
        try:
            async with asyncio.timeout(COUNT_WITHIN):
                await self._count(info.activity_type, input.args, result)
        except Exception as error:
            log.warning(
                "telemetry: could not count %s: %s", info.activity_type, type(error).__name__
            )
        return result

    async def _count(self, step: str, args: Sequence[object], result: object) -> None:
        from opentelemetry import trace

        from bap.workflow.models import Attempt, Matched, Note, PostingView, Reconciled, Resolved

        span = trace.get_current_span()
        instruments = self.root.instruments
        posting = None
        match result:
            case PostingView():
                posting = result
            case Reconciled() | Resolved():
                posting = result.posting
            case _:
                pass
        if posting is not None:
            span.set_attributes(
                {"bap.posting.state": posting.state.value, "bap.posting.attempt": posting.attempt}
            )
        match step, args:
            case "record", [Note(action="finished") as note]:
                state = str(json.loads(note.data)["state"])
                person = await self._asked_a_person()
                approval = "person" if person else "nobody"
                instruments.invoices.add(1, {"state": state, "approved_by": approval})
            case "decide", [Matched() as matched]:
                for check in matched.checks:
                    labels = {"check": check.name.value, "result": check.status.value}
                    instruments.checks.add(1, labels)
                failed = [c.name.value for c in matched.checks if c.status is CheckStatus.FAILED]
                span.set_attribute("bap.checks.failed", failed)
            case "close_attempt", _ if posting is not None:
                outcome = OUTCOMES.get(posting.state, posting.state.value)
                instruments.dispatches.add(1, {"outcome": outcome})
            case "reconcile", [Attempt() as order] if posting is not None:
                if posting.state is not PostingState.DISPATCHED:
                    labels = {"outcome": posting.state.value}
                    instruments.reconciliations.add(1, labels)
                    row = await self.root.database.posting(order.business_key)
                    if row is not None and row.age is not None:
                        instruments.reconciliation_time.record(row.age, labels)
            case _:
                pass

    async def _asked_a_person(self) -> bool:
        """A person answered for this run: a review, or the ledger of an unknown outcome."""
        events = await self.root.database.events(str(activity.info().workflow_id))
        actions = [event.action for event in events]
        if "received" in actions:  # a file that is sent again starts over
            actions = actions[len(actions) - actions[::-1].index("received") :]
        return any(a in ("approved", "ledger accepted") for a in actions)


# --- what leaves the process ---------------------------------------------------------------------


def _scrubbed(inner: SpanExporter) -> SpanExporter:
    """``inner``, given only what may leave: no events, no messages, the attributes in ``KEPT``."""
    # All imports here: a workflow thread ends spans, and its sandbox must not import.
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
    from opentelemetry.trace import Link, SpanKind, Status

    def scrub(span: ReadableSpan) -> ReadableSpan:
        found = span.attributes or {}
        attributes = {key: value for key, value in found.items() if key in KEPT}
        for event in span.events:
            if event.name == "exception" and event.attributes:
                attributes["error.type"] = str(event.attributes.get("exception.type"))
        name = span.name
        method = found.get("http.method") or found.get("http.request.method")
        if method:
            if span.kind is SpanKind.CLIENT:
                url = found.get("http.url") or found.get("url.full")
                if url:
                    attributes["http.route"] = _route(urlsplit(str(url)).path)
            route = attributes.get("http.route")
            name = f"{method} {route}" if route else str(method)
        return ReadableSpan(
            name=name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=attributes,
            links=[Link(link.context) for link in span.links],
            kind=span.kind,
            status=Status(span.status.status_code),
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )

    class _Scrubbed(SpanExporter):
        def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
            return inner.export([scrub(span) for span in spans])

        def shutdown(self) -> None:
            inner.shutdown()

        def force_flush(self, timeout_millis: int = 30_000) -> bool:
            return inner.force_flush(timeout_millis)

    return _Scrubbed()


def _route(path: str) -> str:
    """Of a path that our own code built: a day or a batch id becomes ``{id}``."""
    return "/".join(
        "{id}" if part != "v1" and any(c.isdigit() for c in part) else part
        for part in path.split("/")
    )
