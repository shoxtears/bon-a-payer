"""``python -m bap.eval.arms``: run the extraction arms on dev, score them, keep the results.

Model arms need the gateway on port 8202. Answers are cached by the hash of the request under
``var/``, so a run that stopped goes on where it was and nothing is paid twice.
"""

import argparse
import gzip
import hashlib
import json
import math
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from importlib.metadata import version
from pathlib import Path
from statistics import median
from typing import Any

import anthropic
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request
from pydantic import JsonValue, TypeAdapter

from bap.contracts import FileFormat
from bap.eval import data, fields
from bap.extract.arms import (
    HAIKU,
    Answer,
    ModelArm,
    PageReading,
    answer_of,
    request_hash,
)
from bap.extract.rules import RulesArm
from bap.read import page
from bap.read.page import Page, page_words
from services.gateway import pricing
from services.gateway.client import budget_errors

GATEWAY = "http://127.0.0.1:8202"
LABEL = "arm-choice"
ARMS = ("rules", "llm-text", "llm-vision", "docling+llm")
RUNS = Path("runs")
REPORT = Path("reports/extraction_arms.json")
WORDS = Path("var/words")
ANSWERS = Path("var/answers")
SEEDS = f"{data.DEV_FIRST_SEED}..{data.DEV_FIRST_SEED + data.SIZES['dev'] - 1}"
MAX_BATCH = 1000
BATCH_RESERVE_USD = 5.0
"""The most that the gateway may reserve for one batch."""
RETRIES = 3

_PAGES = TypeAdapter(tuple[Page, ...])
_ANSWER = TypeAdapter(Answer)
_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])


def cached_words(content: bytes) -> tuple[Page, ...]:
    """``page_words``, kept on disk: OCR takes seconds per page. Another version of the reading
    code or of its libraries reads again.
    """
    code = b"".join(p.read_bytes() for p in sorted(Path(page.__file__).parent.glob("*.py")))
    libraries = " ".join(version(n) for n in ("pypdfium2", "rapidocr", "onnxruntime"))
    reader = hashlib.sha256(code + libraries.encode()).hexdigest()[:8]
    path = WORDS / reader / f"{data.sha256(content)}.json"
    if path.exists():
        return _PAGES.validate_json(path.read_bytes())
    pages = page_words(content)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".part")
    temporary.write_bytes(_PAGES.dump_json(pages))
    temporary.replace(path)
    return pages


def client() -> anthropic.Anthropic:
    return anthropic.Anthropic(
        base_url=GATEWAY, api_key="dummy", default_headers={"x-bap-label": LABEL}
    )


@dataclass(frozen=True)
class Options:
    model: str
    mode: str
    thinking: bool
    long_edge: int
    workers: int
    name: str


def _stored(key: str) -> Answer | None:
    path = ANSWERS / f"{key}.json"
    return _ANSWER.validate_json(path.read_bytes()) if path.exists() else None


def _store(key: str, answer: Answer) -> None:
    ANSWERS.mkdir(parents=True, exist_ok=True)
    (ANSWERS / f"{key}.json").write_bytes(_ANSWER.dump_json(answer))


def _ask(api: anthropic.Anthropic, key: str, params: MessageCreateParamsNonStreaming) -> Answer:
    if stored := _stored(key):
        return stored
    started = time.monotonic()
    try:
        with budget_errors():
            message = api.messages.create(**params)
    except anthropic.APIError as error:
        print(f"call failed: {type(error).__name__}: {error.message[:200]}")
        return Answer("", "error")
    answer = answer_of(message, batch=False, latency=time.monotonic() - started)
    _store(key, answer)
    return answer


def reserve_usd(params: MessageCreateParamsNonStreaming) -> float:
    """What the gateway will hold back for this request in a batch."""
    body = _JSON_OBJECT.validate_json(json.dumps(params))
    return pricing.worst_case(body, 0, batch=True) / 1e9


def _chunks(
    requests: dict[str, MessageCreateParamsNonStreaming],
) -> list[dict[str, MessageCreateParamsNonStreaming]]:
    chunks: list[dict[str, MessageCreateParamsNonStreaming]] = []
    held = math.inf
    for key, params in requests.items():
        cost = reserve_usd(params)
        if held + cost > BATCH_RESERVE_USD or len(chunks[-1]) >= MAX_BATCH:
            chunks.append({})
            held = 0.0
        chunks[-1][key] = params
        held += cost
    return chunks


def _collect(api: anthropic.Anthropic, batch_id: str) -> None:
    while api.messages.batches.retrieve(batch_id).processing_status != "ended":
        time.sleep(15)
    for line in api.messages.batches.results(batch_id):
        if line.result.type == "succeeded":
            _store(line.custom_id, answer_of(line.result.message, batch=True))
        else:
            print(f"batch request {line.custom_id[:8]}: {line.result.type}")


def _batched(
    api: anthropic.Anthropic,
    requests: dict[str, MessageCreateParamsNonStreaming],
    pending_file: Path,
) -> dict[str, Answer]:
    pending: list[str] = json.loads(pending_file.read_text()) if pending_file.exists() else []
    # A batch that was sent before the run stopped is collected, not sent again.
    for batch_id in list(pending):
        _collect(api, batch_id)
        pending.remove(batch_id)
        pending_file.write_text(json.dumps(pending))
    missing = {key: p for key, p in requests.items() if not _stored(key)}
    for chunk in _chunks(missing):
        reserved = sum(map(reserve_usd, chunk.values()))
        print(f"batch of {len(chunk)}, the gateway holds back {reserved:.2f} USD", flush=True)
        with budget_errors():
            batch = api.messages.batches.create(
                requests=[Request(custom_id=key, params=p) for key, p in chunk.items()]
            )
        pending.append(batch.id)
        pending_file.parent.mkdir(parents=True, exist_ok=True)
        pending_file.write_text(json.dumps(pending))
        _collect(api, batch.id)
        pending.remove(batch.id)
        pending_file.write_text(json.dumps(pending))
    return {key: _stored(key) or Answer("", "error") for key in requests}


def missing(keys: Iterable[str]) -> list[str]:
    """The requests that have no stored answer yet."""
    return [key for key in keys if _stored(key) is None]


def answered(
    api: anthropic.Anthropic,
    requests: dict[str, MessageCreateParamsNonStreaming],
    pending_file: Path,
) -> dict[str, Answer]:
    """Answers in batches, by request hash. A stored answer is never paid again. Items that a
    batch ends without are asked again, at most three times; what still fails is stored as
    an error and counts as not read (protocol section 3).
    """
    found = _batched(api, requests, pending_file)
    for _ in range(RETRIES):
        if missing(requests):
            found = _batched(api, requests, pending_file)
    for key in missing(requests):
        _store(key, Answer("", "error"))
    return found


def read_all(arm_name: str, items: Sequence[data.Item], options: Options) -> list[PageReading]:
    """The readings of one arm, in the order of ``items``."""
    files = [item.content for item in items]
    if arm_name == "rules":
        rules = RulesArm(words=cached_words)
        return [rules.extract(content) for content in files]
    api = client()
    convert: Callable[[bytes], str] | None = None
    if arm_name == "docling+llm":
        from bap.extract.docling_arm import converter

        convert = converter()
    arm = ModelArm(
        arm_name,
        api,
        model=options.model,
        words=cached_words,
        thinking=options.thinking,
        long_edge=options.long_edge,
        convert=convert,
    )
    requests = arm.requests(files)
    keys = [request_hash(p) for p in requests]
    unique = dict(zip(keys, requests, strict=True))
    if options.mode == "batch":
        pending = ANSWERS / f"pending-{arm_name}-{options.model}.json"
        answers = answered(api, unique, pending)
    else:
        with ThreadPoolExecutor(options.workers) as pool:
            done = pool.map(partial(_ask, api), unique.keys(), unique.values())
            answers = dict(zip(unique, done, strict=True))
    return arm.parse(files, [answers[key] for key in keys])


def _share(hits: int, total: int) -> dict[str, float]:
    share = hits / total if total else 0.0
    error = math.sqrt(share * (1 - share) / total) if total else 0.0
    return {"share": round(share, 4), "standard_error": round(error, 4)}


def _list_price(model: str, readings: Sequence[PageReading], *, batch: bool) -> Decimal:
    """Priced one by one: the long prompt tier of Haiku goes by the single request."""
    total = 0
    for reading in readings:
        usage: JsonValue = {
            "input_tokens": reading.input_tokens,
            "output_tokens": reading.output_tokens,
        }
        total += pricing.cost(model, usage, batch=batch) or 0
    return Decimal(total).scaleb(-9)


def summarise(
    model: str | None,
    results: Sequence[tuple[data.Item, PageReading, fields.Score]],
) -> dict[str, Any]:
    """Figures for all files, and for those with a text layer and the scans apart."""
    summary: dict[str, Any] = {}
    groups = {
        "all": results,
        "text_layer": [r for r in results if r[0].history.file_format is not FileFormat.SCAN],
        "scan": [r for r in results if r[0].history.file_format is FileFormat.SCAN],
    }
    for group, rows in groups.items():
        if not rows:
            continue
        n = len(rows)
        readings = [reading for _, reading, _ in rows]
        scores = [s for _, _, s in rows]
        latencies = [r.latency for r in readings if r.latency is not None]
        tokens_in = sum(r.input_tokens for r in readings)
        tokens_out = sum(r.output_tokens for r in readings)
        figures: dict[str, Any] = {
            "n": n,
            "all_relevant_correct": _share(sum(s.all_relevant for s in scores), n),
            "line_count_errors": sum(s.line_count_error for s in scores),
            "values_rejected": sum(r.rejected for r in readings),
            "values_unreadable": sum(r.unreadable for r in readings),
            "status": dict(Counter(r.status for r in readings)),
            "tokens_per_invoice": {
                "input": round(tokens_in / n),
                "output": round(tokens_out / n),
            },
            "median_latency_s": round(median(latencies), 2) if latencies else None,
            "fields": fields.tally(scores).model_dump(mode="json")["counts"],
        }
        if model:
            figures["usd_per_1000"] = {
                mode: str(round(_list_price(model, readings, batch=mode == "batch") * 1000 / n, 3))
                for mode in ("batch", "single")
            }
        summary[group] = figures
    return summary


def _commit() -> str:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    )
    return head.stdout.strip()


def _write_results(
    path: Path, results: Sequence[tuple[data.Item, PageReading, fields.Score]]
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as out:
        for item, reading, scored in results:
            history = item.history
            line = {
                "history_id": history.history_id,
                "seed": history.seed,
                "sha256": item.sha256,
                "file_format": history.file_format,
                "layout": history.layout,
                "status": reading.status,
                "rejected": reading.rejected,
                "unreadable": reading.unreadable,
                "input_tokens": reading.input_tokens,
                "output_tokens": reading.output_tokens,
                "cost_usd": str(reading.cost),
                "latency_s": reading.latency,
                "all_relevant": scored.all_relevant,
                "line_count_error": scored.line_count_error,
                "fields": scored.fields,
                "doc": reading.doc.model_dump(mode="json", exclude_defaults=True),
                "raw": reading.raw,
            }
            out.write(json.dumps(line, ensure_ascii=False) + "\n")


def _record(key: str, entry: dict[str, Any]) -> None:
    report: dict[str, Any] = json.loads(REPORT.read_text()) if REPORT.exists() else {"runs": {}}
    report["runs"][key] = entry
    report["runs"] = dict(sorted(report["runs"].items()))
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")


def run(arm_name: str, items: Sequence[data.Item], options: Options) -> dict[str, Any]:
    started = time.monotonic()
    readings = read_all(arm_name, items, options)
    results = [
        (item, reading, fields.score(item.history.page, reading.doc))
        for item, reading in zip(items, readings, strict=True)
        if item.history.page is not None
    ]
    model = None if arm_name == "rules" else options.model
    name = f"{options.name}-{arm_name}" + (f"-{model}" if model else "")
    _write_results(RUNS / f"{name}.jsonl.gz", results)
    prompt = None
    if model:
        prompt = ModelArm(arm_name, client()).prompt_hash
    manifest = data.Manifest.model_validate_json((data.MANIFESTS / "dev.json").read_text())
    entry: dict[str, Any] = {
        "arm": arm_name,
        "model": model,
        "git_commit": _commit(),
        "dataset": {"name": "dev", "sha256": manifest.sha256, "seeds": SEEDS},
        "invoices": [items[0].history.seed, items[-1].history.seed],
        "prompt_sha256": prompt,
        "settings": {
            "mode": None if model is None else options.mode,
            "thinking": "off" if model == HAIKU and not options.thinking else "adaptive",
            "effort": "low",
            "long_edge": options.long_edge if arm_name == "llm-vision" else None,
        },
        "paid_usd": str(sum((r.cost for r in readings), Decimal(0))),
        "wall_seconds": round(time.monotonic() - started),
        "results": f"runs/{name}.jsonl.gz",
        "summary": summarise(model, results),
    }
    if model is None:
        entry["settings"] = {}
    _record(name, entry)
    return entry


def dev_items(start: int, n: int) -> list[data.Item]:
    """The invoices ``start`` to ``start + n`` of dev that have a page."""
    items: list[data.Item] = []
    for position, item in enumerate(data.dataset("dev")):
        if position >= start + n:
            break
        if position >= start and item.history.file_format is not FileFormat.UBL:
            items.append(item)
    return items


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval.arms")
    parser.add_argument("--arms", nargs="+", choices=ARMS, required=True)
    parser.add_argument("--n", type=int, required=True, help="dev invoices, with or without page")
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--model", default=HAIKU)
    parser.add_argument("--mode", choices=("single", "batch"), default="batch")
    parser.add_argument("--thinking", action="store_true", help="Haiku: adaptive thinking")
    parser.add_argument("--long-edge", type=int, default=1568)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--name", help="of the run; defaults to the invoice range")
    parser.add_argument("--files", choices=("all", "text-layer", "scan"), default="all")
    args = parser.parse_args()

    items = [
        item
        for item in dev_items(args.start, args.n)
        if args.files == "all"
        or (item.history.file_format is FileFormat.SCAN) == (args.files == "scan")
    ]
    name = args.name or f"dev-{args.start}-{args.start + args.n - 1}"
    options = Options(args.model, args.mode, args.thinking, args.long_edge, args.workers, name)
    scans = [i.content for i in items if i.history.file_format is FileFormat.SCAN]
    with ProcessPoolExecutor(3) as pool:
        list(pool.map(cached_words, scans))
    for arm_name in args.arms:
        entry = run(arm_name, items, options)
        for group, figures in entry["summary"].items():
            print(
                f"{arm_name} {entry['model']} {group}: n={figures['n']}"
                f" all_relevant={figures['all_relevant_correct']}"
                f" rejected={figures['values_rejected']} status={figures['status']}"
                f" tokens={figures['tokens_per_invoice']} usd/1000={figures.get('usd_per_1000')}"
                f" latency={figures['median_latency_s']}"
            )
        print(f"{arm_name}: paid {entry['paid_usd']} USD, {entry['wall_seconds']} s")


if __name__ == "__main__":
    main()
