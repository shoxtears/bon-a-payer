"""Fake Anthropic API payloads and handles on the processes under test."""

import json
import socket
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

SENTINEL_KEY = "sk-ant-test-sentinel-0123456789"
HAIKU = "claude-haiku-5-5"


def message(usage: dict[str, int] | None = None, text: str = "ok") -> dict[str, object]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": HAIKU,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": usage or {"input_tokens": 1000, "output_tokens": 500},
    }


def sse(event: dict[str, object]) -> bytes:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()


def stream_events(input_tokens: int, output_tokens: int) -> list[bytes]:
    start = message({"input_tokens": input_tokens, "output_tokens": 1})
    start.update(content=[], stop_reason=None)
    return [
        sse({"type": "message_start", "message": start}),
        sse(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            }
        ),
        sse(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "ok"},
            }
        ),
        sse({"type": "content_block_stop", "index": 0}),
        sse(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": output_tokens},
            }
        ),
        sse({"type": "message_stop"}),
    ]


@dataclass
class Seen:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass
class Reply:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json"
    chunks: list[bytes] | None = None
    pause: float = 0.0
    """Seconds to wait before answering, or between the chunks of a stream."""


def json_reply(payload: object, status: int = 200, pause: float = 0.0) -> Reply:
    return Reply(status=status, body=json.dumps(payload).encode(), pause=pause)


@dataclass
class FakeUpstream:
    url: str = ""
    seen: list[Seen] = field(default_factory=list[Seen])
    respond: Callable[[Seen], Reply] = lambda _: json_reply(message())


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class Gateway:
    url: str
    process: subprocess.Popen[bytes]
    log: Path
    ledger: Path
    recordings: Path

    def spend(self) -> dict[str, object]:
        return httpx.get(f"{self.url}/spend").raise_for_status().json()

    def post(
        self, body: object, path: str = "/v1/messages", headers: dict[str, str] | None = None
    ) -> httpx.Response:
        return httpx.post(f"{self.url}{path}", json=body, headers=headers, timeout=30)

    def stop(self) -> str:
        self.process.terminate()
        self.process.wait(timeout=10)
        return self.log.read_text()


StartGateway = Callable[..., Gateway]
