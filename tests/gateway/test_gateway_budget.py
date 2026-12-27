import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal

import anthropic
import httpx
import pytest
from gateway_fakes import (
    HAIKU,
    FakeUpstream,
    Reply,
    Seen,
    StartGateway,
    json_reply,
    message,
    stream_events,
)

from services.gateway.client import BudgetExceeded, budget_errors

OPUS = "claude-opus-5-6"


def request(model: str = HAIKU, max_tokens: int = 100, **extra: object) -> dict[str, object]:
    return {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": "hello"}],
    } | extra


def settled(spend: dict[str, object]) -> Decimal:
    return Decimal(str(spend["settled_usd"]))


def reserved(spend: dict[str, object]) -> Decimal:
    return Decimal(str(spend["reserved_usd"]))


def test_budget_blocks_before_sending(upstream: FakeUpstream, start_gateway: StartGateway) -> None:
    gateway = start_gateway()

    response = gateway.post(request(OPUS, max_tokens=3_000_000))

    assert response.status_code == 402
    assert response.json()["error"]["type"] == "budget_exceeded"
    assert upstream.seen == []
    client = anthropic.Anthropic(base_url=gateway.url, api_key="dummy")
    with pytest.raises(BudgetExceeded), budget_errors():
        client.messages.create(
            model=OPUS,
            max_tokens=3_000_000,
            messages=[{"role": "user", "content": "hi"}],
            timeout=10,
        )
    assert upstream.seen == []


@pytest.mark.parametrize(("contingency", "fits"), [("", 19), ("1", 24)])
def test_parallel_calls_cannot_cross_cap(
    upstream: FakeUpstream, start_gateway: StartGateway, contingency: str, fits: int
) -> None:
    gateways = [start_gateway(BAP_ALLOW_CONTINGENCY=contingency) for _ in range(3)]
    upstream.respond = lambda _: json_reply(message(), pause=3.0)
    # Just over 2 USD of worst case each: 40 USD holds 19 of them, 50 USD holds 24.
    body = request(OPUS, max_tokens=100_000)

    with ThreadPoolExecutor(max_workers=60) as pool:
        statuses = list(pool.map(lambda i: gateways[i % 3].post(body).status_code, range(60)))

    assert statuses.count(200) == fits
    assert statuses.count(402) == 60 - fits
    assert len(upstream.seen) == fits


def test_usage_is_settled_and_grouped(start_gateway: StartGateway) -> None:
    gateway = start_gateway()

    assert (
        gateway.post(request(max_tokens=500), headers={"x-bap-label": "arm-choice"}).status_code
        == 200
    )

    spend = gateway.spend()
    assert settled(spend) == Decimal("0.00035")  # 1000 x 0.10 + 500 x 0.50 per MTok
    assert reserved(spend) == 0
    assert spend["cap_usd"] == "40"
    assert spend["overruns"] == 0
    assert list(spend["by_model"]) == [HAIKU]  # type: ignore[arg-type]
    assert list(spend["by_label"]) == ["arm-choice"]  # type: ignore[arg-type]


def test_cache_usage_is_priced(upstream: FakeUpstream, start_gateway: StartGateway) -> None:
    usage = {
        "input_tokens": 10,
        "output_tokens": 0,
        "cache_read_input_tokens": 1000,
        "cache_creation_input_tokens": 3000,
        "cache_creation": {"ephemeral_5m_input_tokens": 1000, "ephemeral_1h_input_tokens": 2000},
    }
    upstream.respond = lambda _: json_reply(message() | {"usage": usage})
    gateway = start_gateway()
    cached = [
        {"type": "text", "text": "x" * 8000, "cache_control": {"type": "ephemeral", "ttl": "1h"}}
    ]

    assert gateway.post(request(system=cached)).status_code == 200

    # 10 x 0.10 + 1000 x 0.01 + 1000 x 0.125 + 2000 x 0.20 per MTok
    assert settled(gateway.spend()) == Decimal("0.000536")
    assert gateway.spend()["overruns"] == 0


def test_cost_above_reservation_is_counted(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    upstream.respond = lambda _: json_reply(message({"input_tokens": 90_000, "output_tokens": 100}))
    gateway = start_gateway()

    assert gateway.post(request()).status_code == 200

    assert gateway.spend()["overruns"] == 1
    assert "exceeds the reservation" in gateway.stop()


def test_streaming_usage_is_settled(upstream: FakeUpstream, start_gateway: StartGateway) -> None:
    upstream.respond = lambda _: Reply(chunks=stream_events(2000, 300))
    gateway = start_gateway()
    client = anthropic.Anthropic(base_url=gateway.url, api_key="dummy")

    with client.messages.stream(
        model=HAIKU, max_tokens=500, messages=[{"role": "user", "content": "x" * 3000}]
    ) as stream:
        final = stream.get_final_message()

    assert final.usage.output_tokens == 300
    assert settled(gateway.spend()) == Decimal("0.00035")  # 2000 x 0.10 + 300 x 0.50
    assert reserved(gateway.spend()) == 0


def test_disconnect_keeps_the_reservation(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    upstream.respond = lambda _: Reply(chunks=stream_events(10, 10), pause=0.5)
    gateway = start_gateway()

    with httpx.stream(
        "POST", f"{gateway.url}/v1/messages", json=request(OPUS, max_tokens=1000, stream=True)
    ) as response:
        next(response.iter_raw())

    deadline = time.monotonic() + 10
    while ledger_states(gateway.ledger) != ["unknown"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ledger_states(gateway.ledger) == ["unknown"]
    assert reserved(gateway.spend()) > Decimal("0.02")  # 1000 output tokens of Opus
    assert settled(gateway.spend()) == 0


def ledger_states(path: object) -> list[str]:
    with closing(sqlite3.connect(str(path))) as db:
        return [row[0] for row in db.execute("SELECT state FROM reservations")]


def test_upstream_errors_settle_at_zero(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    error = {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
    upstream.respond = lambda _: json_reply(error, status=529)
    gateway = start_gateway()

    response = gateway.post(request())

    assert response.status_code == 529
    assert response.json() == error
    assert len(upstream.seen) == 1  # the gateway never retries
    assert settled(gateway.spend()) == reserved(gateway.spend()) == 0


def test_a_batch_that_may_have_started_keeps_its_reservation(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    """A 504 comes from something in between. The batch may be running."""
    upstream.respond = lambda _: json_reply({"error": "Gateway Time-out"}, status=504)
    gateway = start_gateway()
    batch = {"requests": [{"custom_id": "one", "params": request()}]}

    response = gateway.post(batch, "/v1/messages/batches")

    assert response.status_code == 504
    assert response.headers["x-should-retry"] == "false"
    assert settled(gateway.spend()) == 0
    assert reserved(gateway.spend()) > 0


def test_gateway_crash_keeps_the_reservation(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    upstream.respond = lambda _: json_reply(message(), pause=5.0)
    gateway = start_gateway()
    with ThreadPoolExecutor(max_workers=1) as pool:
        call = pool.submit(gateway.post, request(OPUS, max_tokens=1000))
        while not upstream.seen:
            time.sleep(0.02)
        gateway.process.kill()
        gateway.process.wait()
        with pytest.raises(httpx.TransportError):
            call.result()

    restarted = start_gateway()

    assert ledger_states(restarted.ledger) == ["unknown"]
    assert reserved(restarted.spend()) > Decimal("0.02")


@pytest.mark.parametrize(
    "body",
    [
        request(model="claude-opus-4-1"),
        request(tools=[{"type": "web_search_20250305", "name": "web_search"}]),
        request(speed="fast"),
        request(inference_geo="us"),
        request(fallbacks=[{"model": OPUS}]),
        request(context_management={"edits": [{"type": "compact_20260112"}]}),
    ],
    ids=["unknown-model", "server-tool", "fast", "us-only", "fallbacks", "compaction"],
)
def test_unpriced_requests_are_refused(
    upstream: FakeUpstream, start_gateway: StartGateway, body: dict[str, object]
) -> None:
    gateway = start_gateway()

    response = gateway.post(body)

    assert response.status_code == 400
    assert response.json()["type"] == "error"
    assert upstream.seen == []


def test_other_paths_are_404(upstream: FakeUpstream, start_gateway: StartGateway) -> None:
    gateway = start_gateway()

    assert httpx.get(f"{gateway.url}/v1/models").status_code == 404
    assert httpx.get(f"{gateway.url}/v1/messages").status_code == 404
    assert httpx.get(f"{gateway.url}/docs").status_code == 404
    # A web page can post text/plain across origins without a preflight.
    plain = httpx.post(
        f"{gateway.url}/v1/messages",
        content=json.dumps(request()),
        headers={"content-type": "text/plain"},
    )
    assert plain.status_code == 400
    assert upstream.seen == []


def test_document_blocks_are_counted_before_reserving(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    def respond(seen: Seen) -> Reply:
        if seen.path.endswith("/count_tokens"):
            return json_reply({"input_tokens": 30_000_000})
        return json_reply(message())

    upstream.respond = respond
    gateway = start_gateway()
    pdf = {
        "type": "document",
        "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBERi0="},
    }

    response = gateway.post(request(OPUS, messages=[{"role": "user", "content": [pdf]}]))

    assert response.status_code == 402  # 30M tokens of Opus input cost 120 USD
    assert [s.path for s in upstream.seen] == ["/v1/messages/count_tokens"]


def test_count_tokens_is_free(upstream: FakeUpstream, start_gateway: StartGateway) -> None:
    upstream.respond = lambda _: json_reply({"input_tokens": 12})
    gateway = start_gateway()

    body = {"model": HAIKU, "messages": [{"role": "user", "content": "hello"}]}
    response = gateway.post(body, path="/v1/messages/count_tokens")

    assert response.json() == {"input_tokens": 12}
    assert settled(gateway.spend()) == reserved(gateway.spend()) == 0


def test_batch_settles_once(upstream: FakeUpstream, start_gateway: StartGateway) -> None:
    batch = {
        "id": "msgbatch_1",
        "type": "message_batch",
        "processing_status": "ended",
        "request_counts": {
            "processing": 0,
            "succeeded": 1,
            "errored": 1,
            "canceled": 0,
            "expired": 0,
        },
        "created_at": "2026-12-27T00:00:00Z",
        "expires_at": "2026-12-28T00:00:00Z",
        "ended_at": "2026-12-27T00:01:00Z",
        "archived_at": None,
        "cancel_initiated_at": None,
        "results_url": "https://api.anthropic.com/v1/messages/batches/msgbatch_1/results",
    }
    lines = [
        {"custom_id": "a", "result": {"type": "succeeded", "message": message()}},
        {
            "custom_id": "b",
            "result": {
                "type": "errored",
                "error": {"type": "error", "error": {"type": "api_error", "message": "x"}},
            },
        },
    ]
    jsonl = "".join(json.dumps(line) + "\n" for line in lines).encode()

    def respond(seen: Seen) -> Reply:
        if seen.path.endswith("/results"):
            return Reply(body=jsonl, content_type="application/x-jsonl")
        return json_reply(batch)

    upstream.respond = respond
    gateway = start_gateway()
    client = anthropic.Anthropic(base_url=gateway.url, api_key="dummy")

    client.messages.batches.create(
        requests=[
            {
                "custom_id": custom_id,
                "params": {
                    "model": HAIKU,
                    "max_tokens": 1000,
                    "messages": [{"role": "user", "content": "x" * 2000}],
                },
            }
            for custom_id in ("a", "b")
        ]
    )
    assert settled(gateway.spend()) == 0
    assert reserved(gateway.spend()) > Decimal("0.0005")  # 2 x 1000 output tokens at half price

    # results() follows results_url, so this also shows that the gateway rewrites it.
    for _ in range(2):
        results = list(client.messages.batches.results("msgbatch_1"))
        assert [r.custom_id for r in results] == ["a", "b"]

    assert settled(gateway.spend()) == Decimal("0.000175")  # half of 0.00035, the error is free
    assert reserved(gateway.spend()) == 0
