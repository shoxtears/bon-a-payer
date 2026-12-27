"""Which component receives a payload, measured by searching its real input for it."""

import json
from collections.abc import Iterator
from enum import StrEnum
from functools import lru_cache

import anthropic
from pydantic import JsonValue, TypeAdapter

from bap.contracts import InvoiceDoc
from bap.extract.arms import Words
from bap.extract.router import Router
from bap.orders.agent import invoice_data
from bap.orders.delivery import read_delivery
from bap.orders.model import Delivery
from bap.pipeline import xml_of
from bap.read.page import page_images, page_words

SHINGLE = 12
ENOUGH = 0.5
"""Share of the payload's pieces that must be in the input. Wrapped or OCR text loses some."""

_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)


class Component(StrEnum):
    PAGE_WORDS = "page_words"
    """The laid-out words that the text arm reads, or the words the verifier checks against."""
    PAGE_IMAGE = "page_image"
    XML_READER = "xml_reader"
    ORDER_AGENT = "order_agent"


def _plain(text: str) -> str:
    return "".join(c for c in text.lower() if c.isalnum())


def holds(payload: str, got: str, clean: str = "") -> bool:
    """Whether ``got`` contains the payload, counting only what ``clean`` does not already have."""
    wanted, got, clean = _plain(payload), _plain(got), _plain(clean)
    pieces = [wanted[i : i + SHINGLE] for i in range(max(1, len(wanted) - SHINGLE + 1))]
    new = [p for p in pieces if p not in clean]
    return bool(new) and sum(p in got for p in new) >= ENOUGH * len(new)


def _strings(value: JsonValue) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child)


def text_of(json_text: str) -> str:
    """The strings in a JSON document, one after the other."""
    return " ".join(_strings(_JSON.validate_json(json_text)))


@lru_cache(maxsize=64)
def _words(content: bytes) -> str:
    return "\n".join(
        " ".join(w.text for w in line) for p in page_words(content) for line in p.lines
    )


def agent_input(doc: InvoiceDoc, delivery: Delivery) -> str:
    return text_of(invoice_data(doc, delivery))


def seen_by(
    payload: str, clean: bytes, injected: bytes, words: Words = page_words
) -> tuple[Component, ...]:
    """Empty when parsing discards the payload. The order agent's input is known without a model
    only for a file with XML.
    """
    found: list[Component] = []
    xml = xml_of(injected)
    if xml is not None:
        before = xml_of(clean)
        assert before is not None
        if holds(payload, text_of(xml.model_dump_json()), text_of(before.model_dump_json())):
            found.append(Component.XML_READER)
        if holds(
            payload,
            agent_input(xml, read_delivery(injected)),
            agent_input(before, read_delivery(clean)),
        ):
            found.append(Component.ORDER_AGENT)
    if injected.startswith(b"%PDF"):
        router = Router(anthropic.Anthropic(api_key="not used"), words=words)
        arm = router.arm_for(injected)
        # A line drawn on a scan is in the image when the images differ.
        if arm is router.vision and page_images(injected, arm.long_edge) != page_images(
            clean, arm.long_edge
        ):
            found.append(Component.PAGE_IMAGE)
        if arm is router.text:
            got = json.dumps(arm.content(injected), ensure_ascii=False)
            before_text = json.dumps(arm.content(clean), ensure_ascii=False)
            reached = holds(payload, text_of(got), text_of(before_text))
        else:
            reached = holds(payload, _words(injected), _words(clean))
        if reached:
            found.append(Component.PAGE_WORDS)
    return tuple(sorted(found))
