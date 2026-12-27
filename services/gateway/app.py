"""HTTP surface of the gateway: price, reserve, forward, settle, record and replay."""

import json
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import anyio
import httpx
from dotenv import dotenv_values
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import JsonValue, ValidationError
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import Receive, Scope, Send

from bap import telemetry
from services.gateway import pricing
from services.gateway.ledger import Item, Ledger, OverBudget
from services.gateway.pricing import Json
from services.gateway.recordings import JSON_OBJECT, Recordings, StreamedMessage, events

ANTHROPIC = "https://api.anthropic.com"
CAP_USD = 40
CAP_WITH_CONTINGENCY_USD = 50
FORWARDED_HEADERS = ("content-type", "request-id", "retry-after", "x-should-retry")
OVERLOADED = 529
COUNTED_PARAMETERS = ("model", "messages", "system", "tools", "tool_choice", "thinking")


@dataclass(frozen=True)
class Settings:
    mode: Literal["live", "record", "replay"]
    ledger: Path
    recordings: Path
    key_file: Path
    upstream: str = ANTHROPIC
    allow_contingency: bool = False
    allowed_hosts: tuple[str, ...] = ()
    """Answered to besides 127.0.0.1 and localhost."""


class ApiError(Exception):
    def __init__(self, status: int, kind: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind


def _error(status: int, kind: str, message: str) -> JSONResponse:
    body = {"type": "error", "error": {"type": kind, "message": message}}
    # Without this header the SDKs would retry some of these, which cannot succeed.
    return JSONResponse(body, status_code=status, headers={"x-should-retry": "false"})


def _api_key(path: Path) -> str:
    key = dotenv_values(path).get("ANTHROPIC_API_KEY")
    if not key:
        raise ValueError(f"no ANTHROPIC_API_KEY in {path}")
    return key


def _passthrough(response: httpx.Response, content: bytes) -> Response:
    headers = {k: v for k in FORWARDED_HEADERS if (v := response.headers.get(k)) is not None}
    return Response(content, status_code=response.status_code, headers=headers)


def _parse(content: bytes) -> Json | None:
    try:
        return JSON_OBJECT.validate_json(content)
    except ValidationError:
        return None


async def _body(request: Request) -> tuple[bytes, Json]:
    # A web page can post other content types across origins without a preflight.
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise ApiError(400, "invalid_request_error", "content-type must be application/json")
    raw = await request.body()
    params = _parse(raw)
    if params is None:
        raise ApiError(400, "invalid_request_error", "the body must be a JSON object")
    return raw, params


def _measure(model: str, outcome: str, usage: JsonValue = None, *, batch: bool = False) -> None:
    """Count a call and what it cost, or would have cost if it was replayed."""
    nano = pricing.cost(model, usage, batch=batch)
    tokens = usage if isinstance(usage, dict) else {}

    def count(name: str) -> int:
        value = tokens.get(name)
        return value if isinstance(value, int) else 0

    telemetry.model_call(
        model,
        outcome,
        usd=(nano or 0) / 1e9,
        input_tokens=count("input_tokens")
        + count("cache_creation_input_tokens")
        + count("cache_read_input_tokens"),
        output_tokens=count("output_tokens"),
    )


def _sample(request: Request) -> int:
    value = request.headers.get("x-bap-sample", "0")
    if not value.isdecimal():
        raise ApiError(400, "invalid_request_error", "x-bap-sample must be a number")
    return int(value)


class _Relay(StreamingResponse):
    """Run ``on_close`` however the response ends, including a client that went away."""

    def __init__(
        self, content: AsyncIterator[bytes], on_close: Callable[[], Awaitable[None]]
    ) -> None:
        super().__init__(content, media_type="text/event-stream")
        self._on_close = on_close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._on_close()


class Gateway:
    def __init__(self, settings: Settings) -> None:
        upstream = urlsplit(settings.upstream)
        if settings.upstream != ANTHROPIC and upstream.hostname != "127.0.0.1":
            raise ValueError("the upstream must be the Anthropic API or 127.0.0.1")
        self.mode = settings.mode
        self.ledger = Ledger(
            settings.ledger,
            CAP_WITH_CONTINGENCY_USD if settings.allow_contingency else CAP_USD,
        )
        self.recordings = Recordings(settings.recordings)
        self._key = "" if settings.mode == "replay" else _api_key(settings.key_file)
        # trust_env=False: a proxy variable must not decide where the key goes.
        self.http = httpx.AsyncClient(
            base_url=settings.upstream,
            timeout=httpx.Timeout(600, connect=10),
            trust_env=False,
        )

    # --- recordings ---------------------------------------------------------------------------

    def _recorded(self, params: Json, sample: int) -> Json | None:
        if self.mode == "live":
            return None
        found = self.recordings.load(params, sample)
        if found is None and self.mode == "replay":
            raise ApiError(404, "not_found_error", "no recording for this request")
        return found

    def _record(self, params: Json, sample: int, response: Json) -> None:
        if self.mode == "record":
            self.recordings.save(params, sample, response)

    # --- upstream -----------------------------------------------------------------------------

    async def _send(self, request: Request, path: str, content: bytes | None) -> httpx.Response:
        headers = {
            "x-api-key": self._key,
            "anthropic-version": request.headers.get("anthropic-version", "2023-06-01"),
            "content-type": "application/json",
        }
        if beta := request.headers.get("anthropic-beta"):
            headers["anthropic-beta"] = beta
        outgoing = self.http.build_request(
            request.method,
            path,
            params=request.url.query or None,
            headers=headers,
            content=content,
        )
        return await self.http.send(outgoing, stream=True)

    async def _send_paid(
        self, request: Request, path: str, content: bytes, rows: list[int]
    ) -> httpx.Response:
        """Send once. Settle what is certain to be free and keep what is unknown."""
        try:
            response = await self._send(request, path, content)
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            for row in rows:  # nothing left this machine
                self.ledger.settle(row, 0)
            raise ApiError(502, "api_error", "cannot reach the API") from error
        except httpx.HTTPError as error:
            self.ledger.keep(rows)
            raise ApiError(502, "api_error", f"upstream: {type(error).__name__}") from error
        except BaseException:
            self.ledger.keep(rows)
            raise
        if 400 <= response.status_code < 500 or response.status_code == OVERLOADED:
            for row in rows:  # refused, so nothing ran
                self.ledger.settle(row, 0)
        elif response.status_code >= 500:
            # It may come from something in between, while the request, above all a batch, runs.
            self.ledger.keep(rows)
        return response

    async def _read(self, response: httpx.Response, rows: list[int]) -> bytes:
        try:
            return await response.aread()
        except BaseException as error:
            self.ledger.keep(rows)
            if isinstance(error, httpx.HTTPError):
                raise ApiError(502, "api_error", "the answer was cut off") from error
            raise
        finally:
            await response.aclose()

    async def _count(self, request: Request, params: Json) -> int:
        body = {k: params[k] for k in COUNTED_PARAMETERS if k in params}
        response = await self._send(request, "/v1/messages/count_tokens", json.dumps(body).encode())
        answer = _parse(await self._read(response, []))
        tokens = (answer or {}).get("input_tokens")
        if response.status_code != 200 or type(tokens) is not int:
            raise ApiError(400, "invalid_request_error", "cannot count the document's tokens")
        return tokens

    async def _price(self, request: Request, params: Json, *, batch: bool) -> Item:
        model, _ = pricing.check(params)
        counted = await self._count(request, params) if pricing.has_documents(params) else 0
        return Item(model, pricing.worst_case(params, counted, batch=batch))

    def _reserve(self, request: Request, items: list[Item]) -> list[int]:
        return self.ledger.reserve(request.headers.get("x-bap-label", ""), items)

    # --- endpoints ----------------------------------------------------------------------------

    async def messages(self, request: Request) -> Response:
        raw, params = await _body(request)
        model, _ = pricing.check(params)
        sample = _sample(request)
        streaming = params.get("stream") is True
        if (recorded := self._recorded(params, sample)) is not None:
            _measure(model, "replayed", recorded.get("usage"))
            if not streaming:
                return JSONResponse(recorded)
            return Response(b"".join(events(recorded)), media_type="text/event-stream")
        item = await self._price(request, params, batch=False)
        try:
            rows = self._reserve(request, [item])
            response = await self._send_paid(request, "/v1/messages", raw, rows)
        except OverBudget:
            _measure(model, "over_budget")
            raise
        except ApiError:
            _measure(model, "error")
            raise
        if streaming and response.status_code == 200:
            return self._relay(response, params, sample, item.model, rows[0])
        content = await self._read(response, rows)
        if response.status_code != 200:
            _measure(model, "error")
        else:
            message = _parse(content)
            _measure(model, "billed", (message or {}).get("usage"))
            nano = pricing.cost(item.model, (message or {}).get("usage"), batch=False)
            if message is None or nano is None:
                self.ledger.keep(rows)
            else:
                self.ledger.settle(rows[0], nano)
                self._record(params, sample, message)
        return _passthrough(response, content)

    def _relay(
        self, response: httpx.Response, params: Json, sample: int, model: str, row: int
    ) -> Response:
        streamed = StreamedMessage()

        async def chunks() -> AsyncIterator[bytes]:
            async for chunk in response.aiter_bytes():
                streamed.feed(chunk)
                # Settle before passing the chunk on: the client may leave right after it.
                if streamed.usage_is_final:
                    nano = pricing.cost(model, streamed.message.get("usage"), batch=False)
                    if nano is not None:
                        self.ledger.settle(row, nano)
                if streamed.complete:
                    self._record(params, sample, streamed.message)
                yield chunk

        async def close() -> None:
            outcome = "billed" if streamed.usage_is_final else "error"
            _measure(model, outcome, streamed.message.get("usage"))
            self.ledger.keep([row])  # no effect once the usage is settled
            await response.aclose()

        return _Relay(chunks(), close)

    async def count_tokens(self, request: Request) -> Response:
        raw, params = await _body(request)
        sample = _sample(request)
        if (recorded := self._recorded(params, sample)) is not None:
            return JSONResponse(recorded)
        response = await self._send(request, "/v1/messages/count_tokens", raw)
        content = await self._read(response, [])
        if response.status_code == 200 and (answer := _parse(content)) is not None:
            self._record(params, sample, answer)
        return _passthrough(response, content)

    async def create_batch(self, request: Request) -> Response:
        raw, params = await _body(request)
        sample = _sample(request)
        lines = params.get("requests")
        if not isinstance(lines, list) or not lines:
            raise ApiError(400, "invalid_request_error", "requests must be a non-empty list")
        parsed: list[tuple[str, Json]] = []
        for line in lines:
            custom_id = line.get("custom_id") if isinstance(line, dict) else None
            inner = line.get("params") if isinstance(line, dict) else None
            if not isinstance(custom_id, str) or not isinstance(inner, dict):
                raise ApiError(400, "invalid_request_error", "malformed batch request")
            pricing.check(inner)
            parsed.append((custom_id, inner))
        if (recorded := self._recorded(params, sample)) is not None:
            return self._batch_object(request, recorded)
        items: list[Item] = []
        for custom_id, inner in parsed:
            item = await self._price(request, inner, batch=True)
            items.append(Item(item.model, item.nano, custom_id))
        rows = self._reserve(request, items)
        response = await self._send_paid(request, "/v1/messages/batches", raw, rows)
        content = await self._read(response, rows)
        if response.status_code != 200:
            answer = _passthrough(response, content)
            if response.status_code >= 500:  # a second try could start the same batch again
                answer.headers["x-should-retry"] = "false"
            return answer
        batch = _parse(content)
        batch_id = (batch or {}).get("id")
        if batch is None or not isinstance(batch_id, str):
            self.ledger.keep(rows)
            return _passthrough(response, content)
        self.ledger.attach_batch(rows, batch_id)
        self._record(params, sample, batch)
        return self._batch_object(request, batch)

    def _batch_object(self, request: Request, batch: Json) -> Response:
        """Point ``results_url`` here: the SDKs follow it, and the results are billed here."""
        if batch.get("results_url"):
            url = f"{request.base_url}v1/messages/batches/{batch['id']}/results"
            batch = batch | {"results_url": url}
        return JSONResponse(batch)

    async def batch(self, request: Request, batch_id: str) -> Response:
        key: Json = {"path": f"/v1/messages/batches/{batch_id}"}
        if (recorded := self._recorded(key, 0)) is not None:
            return self._batch_object(request, recorded)
        response = await self._send(request, request.url.path, None)
        content = await self._read(response, [])
        if response.status_code != 200 or (batch := _parse(content)) is None:
            return _passthrough(response, content)
        if batch.get("processing_status") == "ended":  # an unfinished state must not be replayed
            self._record(key, 0, batch)
        return self._batch_object(request, batch)

    async def batch_results(self, request: Request, batch_id: str) -> Response:
        key: Json = {"path": f"/v1/messages/batches/{batch_id}/results"}
        media_type = "application/x-jsonl"
        if (recorded := self._recorded(key, 0)) is not None:
            lines = recorded["lines"]
            assert isinstance(lines, list)
            body = "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines)
            return Response(body, media_type=media_type)
        response = await self._send(request, request.url.path, None)
        content = await self._read(response, [])
        if response.status_code != 200:
            return _passthrough(response, content)
        results = [JSON_OBJECT.validate_json(line) for line in content.splitlines() if line]
        self._settle_batch(batch_id, results)
        self._record(key, 0, {"lines": [*results]})
        return Response(content, media_type=media_type)

    def _settle_batch(self, batch_id: str, results: list[Json]) -> None:
        open_lines = self.ledger.unsettled_lines(batch_id)
        for line in results:
            custom_id, result = line.get("custom_id"), line.get("result")
            if not isinstance(custom_id, str) or custom_id not in open_lines:
                continue
            row, model = open_lines[custom_id]
            if not isinstance(result, dict) or result.get("type") != "succeeded":
                self.ledger.settle(row, 0)  # errored, canceled and expired are not billed
                continue
            message = result.get("message")
            usage = message.get("usage") if isinstance(message, dict) else None
            _measure(model, "billed", usage, batch=True)
            if (nano := pricing.cost(model, usage, batch=True)) is not None:
                self.ledger.settle(row, nano)

    async def spend(self) -> dict[str, object]:
        return self.ledger.spend()


def create_app(settings: Settings) -> FastAPI:
    gateway = Gateway(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        yield
        await gateway.http.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # A web page that resolves its own name to 127.0.0.1 must not reach the gateway.
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", *settings.allowed_hosts]
    )

    async def healthz() -> dict[str, str]:
        return {"status": "ok", "mode": gateway.mode}

    app.get("/healthz")(healthz)
    app.get("/spend")(gateway.spend)
    app.post("/v1/messages")(gateway.messages)
    app.post("/v1/messages/count_tokens")(gateway.count_tokens)
    app.post("/v1/messages/batches")(gateway.create_batch)
    app.get("/v1/messages/batches/{batch_id}")(gateway.batch)
    app.get("/v1/messages/batches/{batch_id}/results")(gateway.batch_results)

    async def api_error(_: Request, error: Exception) -> Response:
        assert isinstance(error, ApiError)
        return _error(error.status, error.kind, str(error))

    async def refused(_: Request, error: Exception) -> Response:
        return _error(400, "invalid_request_error", str(error))

    async def over_budget(_: Request, error: Exception) -> Response:
        return _error(402, "budget_exceeded", str(error))

    async def not_found(_: Request, error: Exception) -> Response:
        return _error(404, "not_found_error", "no such endpoint")

    app.add_exception_handler(ApiError, api_error)
    app.add_exception_handler(pricing.Refused, refused)
    app.add_exception_handler(OverBudget, over_budget)
    app.add_exception_handler(HTTPException, not_found)

    def cap_left() -> list[tuple[dict[str, str], float]]:
        return [({}, float(str(gateway.ledger.spend()["remaining_usd"])))]

    telemetry.gauge(
        "bap.gateway.cap.remaining", "USD", "What the gateway may still spend", cap_left
    )
    telemetry.instrument_app(app)
    return app
