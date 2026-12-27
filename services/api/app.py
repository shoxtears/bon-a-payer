"""The HTTP surface behind the review interface.

Authentication is out of scope. A proxy in front of the API authenticates the person and sets
``X-User``; the API takes that name for the audit trail and believes it. The header is required
on every request that changes something, so a web page of another origin cannot send one without
a preflight, which is refused.
"""

import asyncio
import base64
import logging
from collections.abc import AsyncGenerator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated

import httpx
import psycopg
from fastapi import APIRouter, FastAPI, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send
from temporalio.client import (
    WorkflowExecutionStatus,
    WorkflowUpdateFailedError,
    WorkflowUpdateRPCTimeoutOrCancelledError,
)
from temporalio.exceptions import ApplicationError
from temporalio.service import RPCError, RPCStatusCode

from bap import telemetry
from bap.contracts import Mode
from bap.db.store import Event
from bap.erp_client import ErpClient
from bap.risk.calibrate import STOPS
from bap.workflow import worker
from bap.workflow.models import LedgerEvidence, Review
from bap.workflow.workflow import InvoiceWorkflow
from services.api import intake, models, pages, views
from services.api.context import Context

MAX_UPLOAD = 50 * 1024 * 1024
# The form around the file.
MAX_BODY = MAX_UPLOAD + 64 * 1024
POLL = 0.5
KEEPALIVE = 15.0
ANSWER_WITHIN = timedelta(seconds=20)
log = logging.getLogger(__name__)

User = Annotated[str, Header(alias="X-User", min_length=1, max_length=100, pattern=r"\S")]
"""Who acts, as the proxy in front authenticated them."""
Id = Annotated[str, "SHA-256 of the file"]


_NOT_ANSWERED = (WorkflowUpdateFailedError, WorkflowUpdateRPCTimeoutOrCancelledError, RPCError)


class Api:
    def __init__(self, context: Context) -> None:
        self.context = context

    @property
    def dsn(self) -> str:
        return self.context.database.dsn

    async def _row(self, document: str) -> views.Row:
        row = await views.summary(self.dsn, self.context.prefix, document)
        if row is None:
            raise HTTPException(404, "no such invoice")
        return await self._living(row)

    async def _living(self, row: views.Row) -> views.Row:
        """An unfinished invoice whose workflow no longer runs says so."""
        if row.phase in (models.Phase.POSTED, models.Phase.HELD, models.Phase.DISCREPANT):
            return row
        status = await intake.workflow_status(self.context, row.document)
        # Completed: the last events are about to be read.
        if status in (WorkflowExecutionStatus.RUNNING, WorkflowExecutionStatus.COMPLETED):
            return row
        if status is None and row.reason == views.NOT_STARTED:  # the sweeper starts it
            return row
        return row.model_copy(
            update={"phase": models.Phase.GONE, "reason": "the workflow of this invoice is gone"}
        )

    # --- invoices -----------------------------------------------------------------------------

    async def upload(
        self,
        file: UploadFile,
        user: User,
        received_on: Annotated[date | None, Form()] = None,
    ) -> models.Received:
        """Store the file and start its workflow. The same file again changes nothing."""
        content = await file.read(MAX_UPLOAD + 1)
        if len(content) > MAX_UPLOAD:
            raise HTTPException(413, "the file is larger than 50 MB")
        if not content:
            raise HTTPException(422, "the file is empty")
        return await intake.receive(
            self.context,
            content,
            file.filename or "",
            received_on or datetime.now(UTC).date(),
            user,
        )

    async def invoices(
        self,
        view: models.View = models.View.ALL,
        cursor: str | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> models.InvoiceList:
        """Newest first."""
        rows = await views.summaries(self.dsn, self.context.prefix, view, _before(cursor), limit)
        page = rows[:limit]
        living = await asyncio.gather(*(self._living(row) for row in page))
        following = _cursor(page[-1].seq) if len(rows) > limit else None
        return models.InvoiceList(
            items=tuple(row.summary() for row in living), next_cursor=following
        )

    async def invoice(self, document: Id) -> models.Detail:
        row = await self._row(document)
        content = self.context.documents.get(document)
        sizes = await asyncio.to_thread(pages.sizes, content)
        return await views.detail(self.dsn, self.context.prefix, row, sizes)

    async def page(self, document: Id, number: int) -> Response:
        """One page at 150 dpi."""
        await self._row(document)
        content = self.context.documents.get(document)
        cached = self.context.page_cache / f"{document}-{number}.png"
        png = await asyncio.to_thread(pages.image, content, number, cached)
        if png is None:
            raise HTTPException(404, "this invoice has no such page")
        return Response(png, media_type="image/png")

    # --- a person -----------------------------------------------------------------------------

    async def review(self, document: Id, body: models.ReviewBody, user: User) -> Response:
        """Approve or reject the open question, with corrections."""
        await self._row(document)
        review = Review(name=user, **dict(body))
        handle = self.context.temporal.get_workflow_handle(self.context.workflow_id(document))
        try:
            await handle.execute_update(  # pyright: ignore[reportUnknownMemberType]
                InvoiceWorkflow.review, review, rpc_timeout=ANSWER_WITHIN
            )
        except _NOT_ANSWERED as error:
            raise _refused(error) from None
        return Response(status_code=204)

    async def resolve(self, document: Id, body: models.ResolveBody, user: User) -> models.Resolved:
        """Settle an unknown posting on the ERP's closed ledger."""
        await self._row(document)
        evidence = LedgerEvidence(name=user, **dict(body))
        handle = self.context.temporal.get_workflow_handle(self.context.workflow_id(document))
        try:
            state = await handle.execute_update(  # pyright: ignore[reportUnknownMemberType]
                InvoiceWorkflow.resolve, evidence, rpc_timeout=ANSWER_WITHIN
            )
        except _NOT_ANSWERED as error:
            raise _refused(error) from None
        return models.Resolved(state=state)

    async def hold(self, document: Id, body: models.HolderBody, user: User) -> Response:
        """Take a case under one's name, or give it back. Written to the audit trail."""
        row = await self._row(document)
        if row.holder is not None and row.holder != user:
            raise HTTPException(409, f"{row.holder} has this case")
        if body.held and row.phase is models.Phase.POSTED:
            raise HTTPException(409, "this invoice is posted: there is nothing left to do")
        if body.held != (row.holder is not None):
            await self.context.database.record(
                Event(
                    workflow_id=self.context.workflow_id(document),
                    step=None,
                    actor=user,
                    action="taken" if body.held else "given back",
                    data={},
                )
            )
        return Response(status_code=204)

    async def stream(
        self,
        document: Id,
        last_event_id: Annotated[int, Header(alias="Last-Event-ID")] = 0,
    ) -> StreamingResponse:
        """Server-sent events: every audit event, then each new one as it is written."""
        await self._row(document)

        async def send() -> AsyncGenerator[str]:
            last, quiet = last_event_id, 0.0
            while True:
                found = await views.events(self.dsn, self.context.workflow_id(document), last)
                for entry in found:
                    last = entry.id
                    yield f"id: {entry.id}\nevent: audit\ndata: {entry.model_dump_json()}\n\n"
                quiet = 0.0 if found else quiet + POLL
                if quiet >= KEEPALIVE:
                    quiet = 0.0
                    yield ": waiting\n\n"
                await asyncio.sleep(POLL)

        return StreamingResponse(
            send(), media_type="text/event-stream", headers={"cache-control": "no-store"}
        )

    # --- settings and the ledger --------------------------------------------------------------

    def _certification(self) -> worker.Certification:
        return worker.certification(self.context.calibration, worker.installed())

    async def settings(self) -> models.SettingsView:
        current = await self.context.database.settings()
        certification = self._certification()
        return models.SettingsView(
            mode=current.mode,
            kill_switch=current.kill_switch,
            stop=await worker.dial_alpha(self.dsn),
            stops=dial_stops(certification),
            valid=not certification.differences,
            differences=certification.differences,
        )

    async def change_settings(self, body: models.SettingsChange, user: User) -> models.SettingsView:
        database = self.context.database
        certification = self._certification()
        if body.mode is Mode.AUTOMATIC and certification.differences:
            raise HTTPException(409, certification.reason)
        if body.stop is not None:
            stop = next((s for s in dial_stops(certification) if s.alpha == body.stop), None)
            if stop is None:
                raise HTTPException(409, "the dial has no such stop")
            if not stop.available:
                raise HTTPException(409, stop.reason)
            await worker.set_dial(database, stop.alpha, user)
        if body.mode is not None:
            await database.set_mode(body.mode, user)
        if body.kill_switch is not None:
            await database.set_kill_switch(body.kill_switch, user)
        return await self.settings()

    async def ledger(self, reference: Annotated[str, Query(min_length=1)]) -> models.Ledger:
        """What the ERP holds under a reference."""
        async with ErpClient(self.context.erp_url) as erp:
            entries = await erp.search(reference)
        return models.Ledger(reference=reference, entries=entries)

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/api")
        missing: dict[int | str, dict[str, object]] = {404: {"model": models.Problem}}
        refused = missing | {409: {"model": models.Problem}}
        router.post("/invoices", operation_id="upload")(self.upload)
        router.get("/invoices", operation_id="listInvoices")(self.invoices)
        router.get("/invoices/{document}", operation_id="getInvoice", responses=missing)(
            self.invoice
        )
        router.get(
            "/invoices/{document}/pages/{number}.png",
            operation_id="getPage",
            response_class=Response,
            responses=missing | {200: {"content": {"image/png": {}}}},
        )(self.page)
        router.get(
            "/invoices/{document}/stream",
            operation_id="streamEvents",
            response_class=StreamingResponse,
            responses=missing
            | {200: {"content": {"text/event-stream": {}}, "model": models.AuditEntry}},
        )(self.stream)
        router.post(
            "/invoices/{document}/review",
            operation_id="review",
            status_code=204,
            response_class=Response,
            responses=refused,
        )(self.review)
        router.post("/invoices/{document}/resolve", operation_id="resolve", responses=refused)(
            self.resolve
        )
        router.put(
            "/invoices/{document}/holder",
            operation_id="setHolder",
            status_code=204,
            response_class=Response,
            responses=refused,
        )(self.hold)
        router.get("/settings", operation_id="getSettings")(self.settings)
        router.put("/settings", operation_id="changeSettings", responses=refused)(
            self.change_settings
        )
        router.get("/ledger", operation_id="getLedger")(self.ledger)
        router.get("/healthz", operation_id="healthz")(healthz)
        return router


def dial_stops(certification: worker.Certification) -> tuple[models.DialStop, ...]:
    """The three stops of the dial as the calibration report certifies them."""
    found = {c.stop.alpha: c for c in certification.certificates}
    stops: list[models.DialStop] = []
    for stop in STOPS:
        certificate = found.get(stop.alpha)
        threshold = None if certificate is None else certificate.threshold
        reason = certification.reason
        if not reason and certificate is None:
            reason = "the calibration report has no certificate for this stop"
        elif not reason and threshold is None:
            reason = "calibration certified no threshold for this error rate"
        share = sample_size = None
        if certificate is not None and threshold is not None:
            sample_size = certificate.sample_size
            # The loosest step tested at or below the threshold: what it approves, this does.
            tested = [s.approvals for s in certificate.steps if s.threshold <= threshold]
            if tested and sample_size:
                share = Decimal(tested[-1]) / Decimal(sample_size)
        stops.append(
            models.DialStop(
                alpha=stop.alpha,
                delta=stop.delta,
                available=threshold is not None,
                threshold=threshold,
                reason=reason,
                share=share,
                sample_size=sample_size,
            )
        )
    return tuple(stops)


async def healthz() -> dict[str, str]:
    return {"status": "ok"}


def _cursor(seq: int) -> str:
    return base64.urlsafe_b64encode(str(seq).encode()).decode()


def _before(cursor: str | None) -> int | None:
    if cursor is None:
        return None
    try:
        seq = int(base64.urlsafe_b64decode(cursor.encode()))
    except ValueError:
        raise HTTPException(422, "this cursor was not issued here") from None
    if not 0 < seq < 2**63:
        raise HTTPException(422, "this cursor was not issued here")
    return seq


def _refused(error: Exception) -> HTTPException:
    if isinstance(error, WorkflowUpdateFailedError):
        cause = error.cause
        if isinstance(cause, ApplicationError):
            return HTTPException(409, cause.message)
        return HTTPException(409, "the answer was not accepted")
    if isinstance(error, RPCError) and error.status is RPCStatusCode.NOT_FOUND:
        return HTTPException(409, "the workflow of this invoice is not running")
    return HTTPException(503, "the workflow did not answer; read the invoice before you retry")


class _Limit:
    """Refuse a body that is too large before any of it is kept."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in ("POST", "PUT"):
            headers = dict(scope["headers"])
            length = headers.get(b"content-length", b"")
            if b"transfer-encoding" in headers:
                response = JSONResponse({"detail": "state the length of the body"}, 411)
                return await response(scope, receive, send)
            if length.isdigit() and int(length) > MAX_BODY:
                response = JSONResponse({"detail": "the file is larger than 50 MB"}, 413)
                return await response(scope, receive, send)
        await self.app(scope, receive, send)


def _problem(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


async def _http_error(_: Request, error: Exception) -> Response:
    assert isinstance(error, StarletteHTTPException)
    return _problem(error.status_code, str(error.detail))


async def _invalid(_: Request, error: Exception) -> Response:
    assert isinstance(error, RequestValidationError)
    said = (
        f"{'.'.join(str(part) for part in e['loc'][1:]) or 'body'}: {e['msg']}"
        for e in error.errors()
    )
    return _problem(422, "; ".join(said))


async def _unavailable(_: Request, error: Exception) -> Response:
    """The reason goes to the log. No path or trace leaves the API."""
    log.error("request failed", exc_info=error)
    match error:
        case httpx.HTTPError():
            return _problem(502, "the ERP did not answer")
        case RPCError():
            return _problem(503, "the workflow service did not answer")
        case psycopg.OperationalError():
            return _problem(503, "the database did not answer")
        case _:
            return _problem(500, "internal error")


def create_app(context: Context) -> FastAPI:
    worker.installed()  # fixed at the start, like the worker's
    app = FastAPI(
        title="Bon à payer",
        version="1",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.add_middleware(_Limit)
    # A web page that resolves its own name to 127.0.0.1 must not reach the API.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(context.allowed_hosts))
    app.include_router(Api(context).router())
    if context.demo:
        from bap.demo.routes import router

        app.include_router(router(context))
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _invalid)
    for kind in (httpx.HTTPError, RPCError, psycopg.OperationalError, Exception):
        app.add_exception_handler(kind, _unavailable)
    telemetry.instrument_app(app)
    return app
