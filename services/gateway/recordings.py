"""Recorded answers, and the two shapes of a message: one object or a stream of events."""

import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path

from pydantic import JsonValue, TypeAdapter

from services.gateway.pricing import Json

JSON_OBJECT: TypeAdapter[Json] = TypeAdapter(dict[str, JsonValue])
# Fields that do not change the answer. ``metadata`` also identifies the caller.
IGNORED = ("metadata", "stream")


class Recordings:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, request: Json, sample: int) -> Path:
        canonical = json.dumps(
            [_answerable(request), sample],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return self.directory / f"{hashlib.sha256(canonical.encode()).hexdigest()}.json"

    def load(self, request: Json, sample: int) -> Json | None:
        path = self._path(request, sample)
        if not path.exists():
            return None
        response = JSON_OBJECT.validate_json(path.read_bytes())["response"]
        assert isinstance(response, dict)
        return response

    def save(self, request: Json, sample: int, response: Json) -> None:
        path = self._path(request, sample)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"request": _answerable(request), "sample": sample, "response": response}
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
        temporary.replace(path)


def _answerable(request: Json) -> Json:
    kept: Json = {key: value for key, value in request.items() if key not in IGNORED}
    requests = request.get("requests")
    if isinstance(requests, list):  # a batch: the same rule applies to every line
        lines: list[JsonValue] = []
        for line in requests:
            if isinstance(line, dict) and isinstance(params := line.get("params"), dict):
                answerable: Json = dict(line)
                answerable["params"] = _answerable(params)
                lines.append(answerable)
        kept["requests"] = lines
    return kept


def events(message: Json) -> Iterator[bytes]:
    """A recorded message as the server-sent events that would have produced it."""

    def event(kind: str, data: Json) -> bytes:
        payload = json.dumps({"type": kind} | data, ensure_ascii=False)
        return f"event: {kind}\ndata: {payload}\n\n".encode()

    usage = message.get("usage")
    start = message | {"content": [], "stop_reason": None, "stop_sequence": None}
    yield event("message_start", {"message": start})
    content = message.get("content")
    for index, block in enumerate(content if isinstance(content, list) else []):
        assert isinstance(block, dict)
        empty, deltas = _split(block)
        yield event("content_block_start", {"index": index, "content_block": empty})
        for delta in deltas:
            yield event("content_block_delta", {"index": index, "delta": delta})
        yield event("content_block_stop", {"index": index})
    stop: Json = {
        "stop_reason": message.get("stop_reason"),
        "stop_sequence": message.get("stop_sequence"),
    }
    yield event("message_delta", {"delta": stop, "usage": usage})
    yield event("message_stop", {})


def _split(block: Json) -> tuple[Json, list[Json]]:
    """A block as the stream sends it: an empty start, then its parts."""
    match block.get("type"):
        case "text":
            citations = block.get("citations")
            deltas: list[Json] = [{"type": "text_delta", "text": block.get("text")}]
            if isinstance(citations, list):
                deltas += [{"type": "citations_delta", "citation": c} for c in citations]
                return block | {"text": "", "citations": []}, deltas
            return block | {"text": ""}, deltas
        case "thinking":
            return block | {"thinking": "", "signature": ""}, [
                {"type": "thinking_delta", "thinking": block.get("thinking")},
                {"type": "signature_delta", "signature": block.get("signature")},
            ]
        case "tool_use":
            partial = json.dumps(block.get("input"), ensure_ascii=False)
            return block | {"input": {}}, [{"type": "input_json_delta", "partial_json": partial}]
        case _:
            return block, []


class StreamedMessage:
    """Rebuild the message from a stream, to price it and to record it."""

    def __init__(self) -> None:
        self.message: Json = {}
        self.usage_is_final = False
        self.complete = False
        self._buffer = b""
        self._blocks: list[Json] = []
        self._partial_input: dict[int, str] = {}

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split(b"\n")
        for line in lines:
            if line.startswith(b"data:"):
                self._apply(JSON_OBJECT.validate_json(line[5:]))

    def _apply(self, event: Json) -> None:
        kind, index = event.get("type"), event.get("index")
        delta = event.get("delta")
        if kind == "message_start" and isinstance(message := event.get("message"), dict):
            self.message = dict(message)
        elif kind == "content_block_start" and isinstance(
            block := event.get("content_block"), dict
        ):
            self._blocks.append(dict(block))
        elif kind == "content_block_delta" and isinstance(delta, dict) and type(index) is int:
            self._extend(index, delta)
        elif kind == "content_block_stop" and type(index) is int:
            if partial := self._partial_input.pop(index, ""):
                self._blocks[index]["input"] = JSON_OBJECT.validate_json(partial)
        elif kind == "message_delta" and isinstance(delta, dict):
            self.message |= delta
            usage, update = self.message.get("usage"), event.get("usage")
            if isinstance(usage, dict) and isinstance(update, dict):
                self.message["usage"] = usage | {k: v for k, v in update.items() if v is not None}
                self.usage_is_final = True
        elif kind == "message_stop":
            self.message["content"] = list[JsonValue](self._blocks)
            self.complete = True

    def _extend(self, index: int, delta: Json) -> None:
        block = self._blocks[index]
        match delta.get("type"):
            case "text_delta" | "thinking_delta" | "signature_delta" as kind:
                key = kind.removesuffix("_delta")
                block[key] = f"{block.get(key, '')}{delta[key]}"
            case "input_json_delta":
                partial = self._partial_input.get(index, "")
                self._partial_input[index] = f"{partial}{delta['partial_json']}"
            case "citations_delta":
                citations = block.get("citations")
                block["citations"] = [
                    *(citations if isinstance(citations, list) else []),
                    delta["citation"],
                ]
            case _:
                pass
