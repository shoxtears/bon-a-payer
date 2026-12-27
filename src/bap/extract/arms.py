"""The extraction arms. Each turns one PDF into the same ``PageReading``.

A model arm has two steps, ``request`` and ``read``, so that the same code serves single calls
and the Batches API. No arm opens the XML that a PDF may carry.
"""

import base64
import hashlib
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Protocol

import anthropic
from anthropic.types import ContentBlockParam, Message
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from pydantic import ValidationError

from bap.contracts import InvoiceDoc
from bap.extract.build import build
from bap.extract.layout import laid_out
from bap.extract.printed import Printed
from bap.read.page import Page, page_images, page_words
from services.gateway import pricing
from services.gateway.client import budget_errors

PROMPTS = Path(__file__).parent / "prompts"
HAIKU = "claude-haiku-5-5"
# Above the longest answer: 25 lines take about 2,000 tokens.
MAX_TOKENS = 6000

type Words = Callable[[bytes], tuple[Page, ...]]


@dataclass(frozen=True)
class Answer:
    """What came back for one request."""

    text: str
    stop_reason: str
    """The API's stop reason, or ``error`` when there is no message."""
    input_tokens: int = 0
    output_tokens: int = 0
    cost: Decimal = Decimal(0)
    """USD."""
    latency: float | None = None
    """Seconds. None in a batch, where the time of one request is not known."""


@dataclass(frozen=True)
class PageReading:
    doc: InvoiceDoc
    status: str
    """``ok``, or why the reading is empty: ``refusal``, ``max_tokens``,
    ``schema_enforcement_failed``, ``invalid`` or ``error``."""
    rejected: int = 0
    unreadable: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: Decimal = Decimal(0)
    latency: float | None = None
    raw: str = ""


class Arm(Protocol):
    def extract(self, content: bytes) -> PageReading: ...


def answer_of(message: Message, *, batch: bool, latency: float | None = None) -> Answer:
    usage = message.usage.model_dump(mode="json")
    nano = pricing.cost(message.model, usage, batch=batch)
    return Answer(
        text="".join(block.text for block in message.content if block.type == "text"),
        stop_reason=str(message.stop_reason),
        input_tokens=message.usage.input_tokens,
        output_tokens=message.usage.output_tokens,
        cost=Decimal(nano or 0).scaleb(-9),
        latency=latency,
    )


def reading(answer: Answer, pages: Sequence[Page]) -> PageReading:
    """The page reading of one answer. A refused or cut-off answer is an empty reading."""
    result = PageReading(
        InvoiceDoc(),
        answer.stop_reason,
        input_tokens=answer.input_tokens,
        output_tokens=answer.output_tokens,
        cost=answer.cost,
        latency=answer.latency,
        raw=answer.text,
    )
    if answer.stop_reason != "end_turn":
        return result
    try:
        values = Printed.model_validate_json(answer.text)
    except ValidationError:
        return replace(result, status="invalid")
    built = build(values, pages)
    return replace(
        result, doc=built.doc, status="ok", rejected=built.rejected, unreadable=built.unreadable
    )


def _text_block(text: str) -> ContentBlockParam:
    return {"type": "text", "text": text}


@dataclass
class ModelArm:
    """A model that reads either the laid-out words, the page images or a converted document."""

    name: str
    client: anthropic.Anthropic
    model: str = HAIKU
    words: Words = page_words
    thinking: bool = False
    """Haiku only: the other models cannot turn thinking off."""
    long_edge: int = 1568
    """Of the page images, in pixels."""
    convert: Callable[[bytes], str] | None = None
    """Turns the file into the text the model reads. For the Docling arm."""
    _prompt: str = field(init=False)

    def __post_init__(self) -> None:
        self._prompt = (PROMPTS / f"{self.name}.txt").read_text()

    @property
    def prompt_hash(self) -> str:
        return hashlib.sha256(self._prompt.encode()).hexdigest()

    def content(self, content: bytes) -> list[ContentBlockParam]:
        if self.name == "llm-vision":
            blocks: list[ContentBlockParam] = []
            for image in page_images(content, self.long_edge):
                data = base64.standard_b64encode(image).decode()
                blocks.append(
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/jpeg", "data": data},
                    }
                )
            blocks.append(_text_block("Extract the invoice on these pages."))
            return blocks
        text = self.convert(content) if self.convert else laid_out(self.words(content))
        return [_text_block(f"<document>\n{text}\n</document>")]

    def request(self, content: bytes) -> MessageCreateParamsNonStreaming:
        params: MessageCreateParamsNonStreaming = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": self._prompt,
            "messages": [{"role": "user", "content": self.content(content)}],
            "output_config": {
                "effort": "low",
                "format": {"type": "json_schema", "schema": Printed.model_json_schema()},
            },
        }
        if self.model == HAIKU and not self.thinking:
            params["thinking"] = {"type": "disabled"}
        return params

    def read(self, content: bytes, answer: Answer) -> PageReading:
        return reading(answer, self.words(content))

    def extract(self, content: bytes) -> PageReading:
        request = self.request(content)
        started = time.monotonic()
        with budget_errors():
            message = self.client.messages.create(**request)
        latency = time.monotonic() - started
        return self.read(content, answer_of(message, batch=False, latency=latency))

    def requests(self, files: Sequence[bytes]) -> list[MessageCreateParamsNonStreaming]:
        return [self.request(content) for content in files]

    def parse(self, files: Sequence[bytes], answers: Sequence[Answer]) -> list[PageReading]:
        return [self.read(content, a) for content, a in zip(files, answers, strict=True)]


def request_hash(params: MessageCreateParamsNonStreaming) -> str:
    canonical = json.dumps(params, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()
