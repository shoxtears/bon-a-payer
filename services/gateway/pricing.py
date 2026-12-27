"""What a request can cost at most, and what it did cost. Money is integer nano-dollars.

Prices are from https://platform.claude.com/docs/en/about-claude/pricing, read on 2026-12-27.
A price of 1 USD per million tokens is 1000 nano-dollars per token.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass

from pydantic import JsonValue

type Json = dict[str, JsonValue]


@dataclass(frozen=True)
class Rates:
    input: int
    output: int
    write_5m: int
    write_1h: int
    read: int


HAIKU_LONG_PROMPT = 100_000
"""Claude Haiku 5.5 charges a higher price for the whole request above this many prompt tokens."""

SONNET = Rates(2000, 10_000, 2500, 4000, 100)
OPUS = Rates(4000, 20_000, 5000, 8000, 200)
PRICES: dict[str, tuple[Rates, Rates]] = {
    "claude-haiku-5-5": (Rates(100, 500, 125, 200, 10), Rates(500, 2500, 625, 1000, 50)),
    "claude-sonnet-5-6": (SONNET, SONNET),
    "claude-opus-5-6": (OPUS, OPUS),
}

# https://platform.claude.com/docs/en/build-with-claude/vision: the high resolution tier,
# which all three models use, downscales every image to at most this many tokens.
MAX_IMAGE_TOKENS = 4784
# Added by the API and not part of the request: the tool use system prompt (286 to 406
# tokens) and the tokens that frame messages.
OVERHEAD_TOKENS = 1000

# A parameter that is not listed may change the price, so the request is refused.
PARAMETERS = frozenset(
    {
        "model",
        "max_tokens",
        "messages",
        "system",
        "tools",
        "tool_choice",
        "thinking",
        "output_config",
        "stop_sequences",
        "temperature",
        "top_p",
        "top_k",
        "metadata",
        "stream",
        "service_tier",
        "cache_control",
        "context_management",
        "inference_geo",
        "speed",
        "diagnostics",
    }
)


class Refused(ValueError):
    """The gateway cannot put a price on this request."""


def check(params: Json) -> tuple[str, int]:
    """Return model and ``max_tokens`` of a Messages request that can be priced."""
    model = params.get("model")
    if not isinstance(model, str) or model not in PRICES:
        raise Refused(f"unknown model: {model!r}; priced models are {', '.join(PRICES)}")
    max_tokens = params.get("max_tokens")
    if type(max_tokens) is not int or max_tokens < 0:
        raise Refused("max_tokens must be a non-negative integer")
    if unknown := params.keys() - PARAMETERS:
        raise Refused(f"unsupported parameters: {', '.join(sorted(unknown))}")
    if params.get("speed") not in (None, "standard"):
        raise Refused("fast mode has its own prices")
    if params.get("inference_geo") not in (None, "global"):
        raise Refused("data residency has its own prices")
    tools = params.get("tools")
    for tool in tools if isinstance(tools, list) else []:
        if isinstance(tool, dict) and tool.get("type") not in (None, "custom"):
            raise Refused(f"only custom tools are allowed, not {tool.get('type')!r}")
    management = params.get("context_management")
    if "compact" in json.dumps(management):
        raise Refused("compaction is billed as extra requests")
    return model, max_tokens


def _nodes(value: JsonValue) -> Iterator[Json]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from _nodes(child)


def has_documents(params: Json) -> bool:
    return any(node.get("type") == "document" for node in _nodes(params.get("messages")))


def _strip_media(value: JsonValue, images: list[None]) -> JsonValue:
    """Drop image and document sources, whose tokens are not proportional to their bytes."""
    if isinstance(value, list):
        return [_strip_media(child, images) for child in value]
    if not isinstance(value, dict):
        return value
    kind = value.get("type")
    if kind in ("image", "document") and isinstance(value.get("source"), dict):
        if kind == "image":
            images.append(None)
        return {key: child for key, child in value.items() if key != "source"}
    # The input of a tool call is the caller's own data, so all of it is text.
    return {
        key: child if key == "input" else _strip_media(child, images)
        for key, child in value.items()
    }


def input_bound(params: Json, counted_tokens: int) -> int:
    """Upper bound on the prompt tokens.

    A token is at least one byte, so the UTF-8 length of the whole request bounds its text.
    ``counted_tokens`` is the answer of ``count_tokens`` when the request has documents, else 0.
    """
    images: list[None] = []
    stripped = _strip_media(params, images)
    text = len(json.dumps(stripped, ensure_ascii=False).encode())
    return text + len(images) * MAX_IMAGE_TOKENS + counted_tokens + OVERHEAD_TOKENS


def worst_case(params: Json, counted_tokens: int, *, batch: bool) -> int:
    """Price of the largest possible answer to the largest possible reading of the prompt."""
    model, max_tokens = check(params)
    prompt = input_bound(params, counted_tokens)
    rates = PRICES[model][prompt > HAIKU_LONG_PROMPT]
    input_rate = rates.input
    controls = [c for node in _nodes(params) if isinstance(c := node.get("cache_control"), dict)]
    if controls:
        hour = any(c.get("ttl") == "1h" for c in controls)
        input_rate = rates.write_1h if hour else rates.write_5m
    return _discount(prompt * input_rate + max_tokens * rates.output, batch)


def _discount(nano: int, batch: bool) -> int:
    return (nano + 1) // 2 if batch else nano


def _count(usage: Json, key: str) -> int:
    value = usage.get(key)
    return value if type(value) is int else 0


def cost(model: str, usage: JsonValue, *, batch: bool) -> int | None:
    """Price of the reported usage, or ``None`` if the usage is not complete."""
    if not isinstance(usage, dict):
        return None
    if type(usage.get("input_tokens")) is not int or type(usage.get("output_tokens")) is not int:
        return None
    fresh = _count(usage, "input_tokens")
    read = _count(usage, "cache_read_input_tokens")
    split = usage.get("cache_creation")
    if isinstance(split, dict):
        short = _count(split, "ephemeral_5m_input_tokens")
        hour = _count(split, "ephemeral_1h_input_tokens")
    else:  # without the split, assume the dearer of the two
        short, hour = 0, _count(usage, "cache_creation_input_tokens")
    rates = PRICES[model][fresh + read + short + hour > HAIKU_LONG_PROMPT]
    nano = (
        fresh * rates.input
        + read * rates.read
        + short * rates.write_5m
        + hour * rates.write_1h
        + _count(usage, "output_tokens") * rates.output
    )
    if usage.get("inference_geo") == "us":  # a workspace default can impose it
        nano = (nano * 11 + 9) // 10
    return _discount(nano, batch)
