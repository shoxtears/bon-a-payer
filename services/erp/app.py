"""HTTP surface of the ERP, with the faults that make its answers unreliable."""

import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.protocols.http.h11_impl import RequestResponseCycle

from bap import telemetry
from services.erp import shapes
from services.erp.store import Store

PAGE_SIZE = 50
FAR_TOO_LATE = 60.0
CONNECTION = "erp.connection"


@dataclass(frozen=True)
class Settings:
    db: Path
    admin: bool = False
    commit_delay: float = 30.0
    """Longest time after which a booking whose response was lost can still appear."""
    allowed_hosts: tuple[str, ...] = ()
    """Answered to besides 127.0.0.1 and localhost."""


class Fault(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reference: str
    kind: Literal[
        "none",
        "drop_response",
        "late_commit",
        "lost_request",
        "error_500_before",
        "error_500_after",
        "timeout",
        "timeout_no_commit",
        "reject",
        "error_422_after",
    ]
    delay: float | None = Field(default=None, ge=0)


class _HangUp(Response):
    """Close the connection without sending a byte. Needs uvicorn's h11 protocol."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        cycle = scope[CONNECTION]
        assert isinstance(cycle, RequestResponseCycle)
        cycle.disconnected = True  # or uvicorn answers 500 on our behalf
        cycle.transport.close()


def _server_error() -> Response:
    return JSONResponse({"CODE_ERR": "ERR_INTERNE", "MOTIF": "internal error"}, status_code=500)


def _page(rows: Sequence[shapes.Row], page: int) -> dict[str, object]:
    start = (page - 1) * PAGE_SIZE
    return {
        "PAGE": page,
        "NB_PAGES": -(-len(rows) // PAGE_SIZE),
        "NB_TOT": len(rows),
        "LIGNES": [row.model_dump() for row in rows[start : start + PAGE_SIZE]],
    }


class Erp:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = Store(settings.db)

    async def book_late_commits(self) -> None:
        while True:
            self.store.book_due()
            await asyncio.sleep(0.02)

    # --- reading ------------------------------------------------------------------------------

    async def company(self) -> dict[str, object]:
        company = self.store.company()
        answer: dict[str, object] = {"JOUR_COMPTABLE": self.store.current_day()}
        if company:
            answer.update(company.model_dump())
        return answer

    async def supplier(
        self, CODE_FRS: str | None = None, PAGE: int = 1
    ) -> shapes.Supplier | dict[str, object]:
        if CODE_FRS is None:
            return _page(self.store.suppliers(), max(PAGE, 1))
        supplier = self.store.supplier(CODE_FRS)
        if supplier is None:
            raise HTTPException(404, "unknown supplier")
        return supplier

    async def articles(self, CODE_FRS: str, PAGE: int = 1) -> dict[str, object]:
        return _page(self.store.articles(CODE_FRS), max(PAGE, 1))

    async def orders(
        self, CODE_FRS: str | None = None, NO_CDE: str | None = None, PAGE: int = 1
    ) -> shapes.Order | dict[str, object]:
        if NO_CDE is not None:
            order = self.store.order(NO_CDE)
            if order is None:
                raise HTTPException(404, "unknown order")
            return order
        if CODE_FRS is None:
            raise HTTPException(422, "give CODE_FRS or NO_CDE")
        return _page(self.store.orders(CODE_FRS), max(PAGE, 1))

    async def receipts(self, NO_CDE: str, PAGE: int = 1) -> dict[str, object]:
        return _page(self.store.receipts(NO_CDE), max(PAGE, 1))

    async def invoices(self, CODE_FRS: str, PAGE: int = 1) -> dict[str, object]:
        return _page(self.store.invoices(CODE_FRS), max(PAGE, 1))

    async def search(self, reference: str) -> dict[str, list[shapes.Entry]]:
        return {"ECRITURES": self.store.search(reference)}

    async def journal(self, day: date) -> dict[str, list[shapes.Entry]]:
        entries = self.store.journal(day)
        if entries is None:
            raise HTTPException(409, "the day is not closed")
        return {"LIGNES": entries}

    # --- booking ------------------------------------------------------------------------------

    async def book(self, booking: shapes.Booking) -> Response:
        kind, delay = self.store.take_fault(booking.REF_LIBRE)
        match kind:
            case "lost_request":
                return _HangUp()
            case "late_commit":
                self.store.book_later(
                    booking, self.settings.commit_delay if delay is None else delay
                )
                return _HangUp()
            case "error_500_before":
                return _server_error()
            case "reject":
                reason = {"CODE_ERR": "FRS_BLOQUE", "MOTIF": "the supplier account is blocked"}
                return JSONResponse(reason, status_code=422)
            case "timeout_no_commit":
                await asyncio.sleep(FAR_TOO_LATE if delay is None else delay)
                return _HangUp()
            case _:
                pass
        number = self.store.book(booking)
        match kind:
            case "drop_response":
                return _HangUp()
            case "error_500_after":
                return _server_error()
            case "error_422_after":
                reason = {"CODE_ERR": "ERR_INTERNE", "MOTIF": "internal error"}
                return JSONResponse(reason, status_code=422)
            case "timeout":
                await asyncio.sleep(FAR_TOO_LATE if delay is None else delay)
            case _:
                pass
        return JSONResponse({"NO_ECR": number})

    # --- admin --------------------------------------------------------------------------------

    async def queue_fault(self, fault: Fault) -> dict[str, str]:
        self.store.queue_fault(fault.reference, fault.kind, fault.delay)
        return {"status": "ok"}

    async def load(self, world: shapes.World) -> dict[str, str]:
        self.store.load(world)
        return {"status": "ok"}

    async def reset(self) -> dict[str, str]:
        self.store.reset()
        return {"status": "ok"}

    async def close_day(self) -> dict[str, str]:
        return {"JOUR": self.store.close_day()}

    async def audit(self) -> dict[str, list[dict[str, str | None]]]:
        return {"EVENTS": self.store.audit_events()}


def create_app(settings: Settings) -> ASGIApp:
    erp = Erp(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        committer = asyncio.create_task(erp.book_late_commits())
        yield
        committer.cancel()
        with suppress(asyncio.CancelledError):
            await committer
        erp.store.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", *settings.allowed_hosts]
    )

    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.get("/healthz")(healthz)
    app.get("/api/societe")(erp.company)
    app.get("/api/tiers")(erp.supplier)
    app.get("/api/articles")(erp.articles)
    app.get("/api/commandes")(erp.orders)
    app.get("/api/receptions")(erp.receipts)
    app.get("/api/factures")(erp.invoices)
    app.get("/api/ecritures")(erp.search)
    app.post("/api/ecritures", response_model=None)(erp.book)
    app.get("/api/journal/{day}")(erp.journal)
    if settings.admin:
        app.post("/admin/faults")(erp.queue_fault)
        app.post("/admin/load")(erp.load)
        app.post("/admin/reset")(erp.reset)
        app.post("/admin/close-day")(erp.close_day)
        app.get("/admin/audit")(erp.audit)

    telemetry.instrument_app(app)

    async def serve(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            request = Request(scope)
            erp.store.audit("request", method=request.method, path=request.url.path)
            # uvicorn's own ``send`` is a method of the object that owns the connection. Only
            # here is it still unwrapped by the middlewares.
            scope[CONNECTION] = getattr(send, "__self__", None)
        await app(scope, receive, send)

    return serve
