"""``python -m bap.eval.baselines``: the pipeline over dev and the simpler rules it is compared
with (``docs/PREREGISTRATION.md`` sections 4 and 5).

The readings of dev come from ``runs/``; no reading call is made. ``--model-n`` asks the model
of baselines (b) and (c) about the first n invoices, through the gateway.
"""

# scikit-learn has no types. ``logistic_risks`` is the only caller.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

import argparse
import gzip
import json
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Literal

import anthropic
import numpy as np
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from pydantic import JsonValue, TypeAdapter, ValidationError
from sklearn.linear_model import LogisticRegression

from bap.contracts import (
    CheckName,
    CheckResult,
    CheckStatus,
    FileFormat,
    History,
    InvoiceDoc,
    InvoiceReading,
    Model,
    OrderLink,
    Records,
)
from bap.eval import arms, binding, data
from bap.eval.judge import Scored, broken_rules, differing_values, score
from bap.extract.arms import HAIKU, Answer, request_hash
from bap.extract.title import headings
from bap.match.case import codes_for, read_line
from bap.pipeline import Judgement, assess, books_of, no_search, read_invoice, source_of
from bap.read.container import open_file
from bap.risk.calibrate import STOPS, THRESHOLDS, Judged, choose_start
from bap.risk.mcnemar import mcnemar

SEED = 20261227
LABEL = "baseline-llm"
CALIBRATION_SIZE = 3000
# Thinking counts against it, and a cut answer counts as a hold.
MAX_TOKENS = 8000
PROMPT = Path(__file__).parent / "prompts" / "baseline.txt"
# Parts 1 and 2 of docs/POLICY.md as version 1 sent them. (b) and (c) belong to version 1, and
# another text would give every stored answer another key.
POLICY = Path(__file__).parent / "prompts" / "policy-v1.md"
ROWS = Path("runs/dev-pipeline.jsonl.gz")
PENDING = arms.ANSWERS / "pending-baseline.json"
_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)


# --- (b) and (c): a model --------------------------------------------------------------------


class Answered(Model):
    decision: Literal["approve", "hold"]
    reason: str
    confidence: int


def _bare(value: JsonValue) -> JsonValue:
    """A dumped document without the evidence: each field is its value."""
    if isinstance(value, list):
        return [_bare(item) for item in value]
    if isinstance(value, dict):
        if value.keys() <= {"value", "evidence"}:
            return value.get("value")
        return {key: _bare(item) for key, item in value.items()}
    return value


def document(doc: InvoiceDoc) -> JsonValue:
    """The values of a document, without the evidence."""
    # Without what version 2 reads besides: the stored answers of (b) and (c) keep their keys.
    added = {"document_type", "preceding_invoice"}
    dumped = doc.model_dump(mode="json", exclude_defaults=True, exclude=added)
    return _bare(dumped)


def _dumped(models: Sequence[Model]) -> list[JsonValue]:
    return [model.model_dump(mode="json") for model in models]


def case_json(
    reading: InvoiceReading, records: Records, received_on: date, link: OrderLink | None
) -> str:
    """What the model is told about one case. ``records`` are the books of the case."""
    lines = [read_line(i, line) for i, line in enumerate(source_of(reading).lines)]
    billed = {code for line in lines for code in codes_for(line, records.catalogue)}
    case: dict[str, JsonValue] = {
        "received_on": received_on.isoformat(),
        "invoice_from_xml": None if reading.xml is None else document(reading.xml),
        "invoice_from_page": None if reading.page is None else document(reading.page),
        "orders_found_by_search": None if link is None else list(link.order_numbers),
        "books": {
            "buyer": records.buyer.model_dump(mode="json"),
            "suppliers": _dumped(records.suppliers),
            "orders": _dumped(records.orders),
            "goods_receipts": _dumped(records.receipts),
            "earlier_invoices": _dumped(records.invoices),
            "catalogue": _dumped([c for c in records.catalogue if c.article in billed]),
        },
    }
    return json.dumps(case, ensure_ascii=False)


def system_prompt() -> str:
    """The instruction and parts 1 and 2 of the policy, without its log of corrections."""
    return PROMPT.read_text() + POLICY.read_text()


def request(case: str) -> MessageCreateParamsNonStreaming:
    return {
        "model": HAIKU,
        "max_tokens": MAX_TOKENS,
        "system": system_prompt(),
        "messages": [{"role": "user", "content": case}],
        "output_config": {
            "format": {"type": "json_schema", "schema": Answered.model_json_schema()}
        },
    }


def opinion_of(answer: Answer) -> Answered:
    """A refused, cut or unusable answer is a hold with confidence 0."""
    refused = Answered(decision="hold", reason=f"no answer: {answer.stop_reason}", confidence=0)
    if answer.stop_reason != "end_turn":
        return refused
    try:
        found = Answered.model_validate_json(answer.text)
    except ValidationError:
        return refused
    return found if 0 <= found.confidence <= 100 else refused


def ask(
    requests: Sequence[MessageCreateParamsNonStreaming],
    *,
    label: str = LABEL,
    pending: Path = PENDING,
) -> list[Answer]:
    """The answers of the model, in the order of ``requests``."""
    api = anthropic.Anthropic(
        base_url=arms.GATEWAY, api_key="dummy", default_headers={"x-bap-label": label}
    )
    keys = [request_hash(p) for p in requests]
    found = arms.answered(api, dict(zip(keys, requests, strict=True)), pending)
    return [found[key] for key in keys]


# --- (d): a regression on the eleven results ----------------------------------------------------


def _one_hot(checks: Sequence[CheckResult]) -> list[float]:
    status = {c.name: c.status for c in checks}
    return [float(status.get(name) is value) for name in CheckName for value in CheckStatus]


def logistic_risks(
    train: Sequence[Sequence[CheckResult]],
    losses: Sequence[bool],
    cases: Sequence[Sequence[CheckResult]],
) -> list[float]:
    """The risk of loss of each case, from a logistic regression with standard settings."""
    model = LogisticRegression().fit(np.array([_one_hot(c) for c in train]), np.array(losses))
    found = model.predict_proba(np.array([_one_hot(c) for c in cases]))
    return [float(row[1]) for row in found]


# --- Comparing --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """What the rules know about one invoice."""

    checks: tuple[CheckResult, ...]
    vetoed: bool
    opinion: Answered | None = None
    risk: float | None = None
    """Of loss, by the regression."""


class Baseline(StrEnum):
    NO_FAIL = "a"
    MODEL = "b"
    CONFIDENCE = "c"
    LOGISTIC = "d"


def _failed(item: Candidate) -> bool:
    return any(c.status is CheckStatus.FAILED for c in item.checks)


def quality(baseline: Baseline, item: Candidate) -> float:
    match baseline:
        case Baseline.NO_FAIL:
            return float(not _failed(item))
        case Baseline.MODEL:
            assert item.opinion is not None
            return float(item.opinion.decision == "approve")
        case Baseline.CONFIDENCE:
            assert item.opinion is not None
            return item.opinion.confidence
        case Baseline.LOGISTIC:
            assert item.risk is not None
            return -item.risk


def own_approvals(baseline: Baseline, items: Sequence[Candidate]) -> list[int] | None:
    """What the rule approves by itself. A confidence alone approves nothing."""
    if baseline is Baseline.CONFIDENCE:
        return None
    cut = -0.5 if baseline is Baseline.LOGISTIC else 1.0
    return [i for i, item in enumerate(items) if quality(baseline, item) >= cut]


def ranking(baseline: Baseline, items: Sequence[Candidate], seed: int = SEED) -> list[int]:
    """The positions of ``items`` from best to worst, ties in a random order."""
    tie = np.random.default_rng(seed).permutation(len(items))
    return sorted(range(len(items)), key=lambda i: (-quality(baseline, items[i]), tie[i]))


def with_vetoes(order: Sequence[int], items: Sequence[Candidate]) -> list[int]:
    return sorted(order, key=lambda i: items[i].vetoed)


def holm(p_values: Sequence[float]) -> list[float]:
    """Holm's adjusted p-values, in the order given."""
    adjusted = [1.0] * len(p_values)
    running = 0.0
    order = sorted(range(len(p_values)), key=lambda i: p_values[i])
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(p_values) - rank) * p_values[i]))
        adjusted[i] = running
    return adjusted


# --- The run on dev ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    position: int
    history: History
    reading: InvoiceReading
    plain: Judgement
    """Without an order search."""
    searched: Judgement
    """With the set search. This is our rule."""
    scored_plain: Scored
    scored: Scored


def judge_one(position: int, item: data.Item, page: InvoiceDoc | None) -> Row:
    """One invoice with the reading of its page, judged with and without the order search."""
    history = item.history
    reading = read_invoice(item.content, page, history.records, words=arms.cached_words)
    plain = assess(reading, history.records, history.received_on, no_search)
    searched = assess(reading, history.records, history.received_on)
    return Row(
        position,
        history,
        reading,
        plain,
        searched,
        score(history, plain),
        score(history, searched),
    )


def dev_rows() -> list[Row]:
    pages: dict[int, InvoiceDoc] = {}
    for name in ("llm-text", "llm-vision"):
        pages |= dict(binding.readings(Path(f"runs/dev-final-{name}-{HAIKU}.jsonl.gz")))
    rows: list[Row] = []
    for position, item in enumerate(data.dataset("dev")):
        history = item.history
        page = pages.get(history.seed)
        if history.file_format is not FileFormat.UBL:
            assert page is not None, f"no recorded reading for seed {history.seed}"
            scan = history.file_format is FileFormat.SCAN
            assert open_file(item.content).has_text_layer is not scan  # the arm that was recorded
            # The readings are older than the check of the kind of document, which needs no model.
            names = (page.supplier.name.value or "", page.buyer.name.value or "")
            found = headings(arms.cached_words(item.content), names)
            page = page.model_copy(update={"document_type": found})
        rows.append(judge_one(position, item, page))
    return rows


def _judged(scored: Scored) -> Judged:
    """For ``dial``, which approves from the score on: the lowest threshold that approves."""
    score = scored.approved[0] if scored.approved else scored.score
    return Judged(scored.vetoed, score, scored.loss)


def approves(scored: Scored, threshold: int | None) -> bool:
    return threshold in scored.approved


def pipeline_figures(rows: Sequence[Row], scores: Sequence[Scored]) -> dict[str, JsonValue]:
    behind = [s for s in scores if not s.vetoed]
    stops: list[JsonValue] = []
    for stop, start in zip(STOPS, starts(scores), strict=True):
        approved = [s for s in scores if approves(s, start)]
        wrong = [s for s in approved if s.loss]
        stops.append(
            {
                "alpha": str(stop.alpha),
                "threshold": start,
                "approvals": len(approved),
                "straight_through": len(approved) / len(rows),
                "wrong": len(wrong),
                "wrong_policy": sum(s.loss_policy for s in wrong),
                "wrong_orders": sum(s.loss_orders for s in wrong),
                "wrong_values": sum(s.loss_values for s in wrong),
                "wrong_booking": sum(s.loss_booking for s in wrong),
            }
        )
    return {
        "n": len(rows),
        "vetoed": sum(s.vetoed for s in scores),
        "approvable": sum(not s.loss_policy for s in scores),
        "score_behind_vetoes": {
            str(t): {
                "n": sum(s.score == t for s in behind),
                "losses": sum(s.score == t and s.loss for s in behind),
            }
            for t in THRESHOLDS
            if any(s.score == t for s in behind)
        },
        "losses_behind_vetoes": {
            "policy": sum(s.loss_policy for s in behind),
            "orders": sum(s.loss_orders for s in behind),
            "values": sum(s.loss_values for s in behind),
            "booking": sum(s.loss_booking for s in behind),
            "any": sum(s.loss for s in behind),
        },
        "stops": stops,
    }


def explain(row: Row) -> dict[str, object]:
    """Everything that bears on the cause of one judgement."""
    history, judged = row.history, row.searched
    errors: dict[str, str] = {}
    if row.reading.page is not None and history.page is not None:
        read = row.reading.page
        for path, outcome in binding.errors(history.page, read).items():
            errors[path] = outcome.value
    return {
        "position": row.position,
        "seed": history.seed,
        "format": history.file_format.value,
        "tags": list(history.tags),
        "score": row.scored.score,
        "broken_rules": list(broken_rules(history)),
        "differing_values": differing_values(history, judged),
        "posted_orders": list(judged.request.order_numbers if judged.request else ()),
        "not_booked": list(judged.unbooked),
        "true_orders": list(history.billed_orders),
        "link": None if judged.link is None else judged.link.reason,
        "reading_errors": errors,
        "checks": {
            c.name.value: f"{c.status.value}: {c.reason}"
            for c in judged.checks
            if c.status in (CheckStatus.FAILED, CheckStatus.MISSING)
        },
    }


def candidates(
    rows: Sequence[Row], opinions: Sequence[Answered | None], risks: Sequence[float]
) -> list[Candidate]:
    return [
        Candidate(row.searched.checks, row.scored.vetoed, opinion, risk)
        for row, opinion, risk in zip(rows, opinions, risks, strict=True)
    ]


def starts(scores: Sequence[Scored]) -> list[int]:
    """The starting threshold of each stop."""
    judged = [_judged(s) for s in scores]
    return [choose_start(judged, stop, CALIBRATION_SIZE) for stop in STOPS]


def comparison(
    scores: Sequence[Scored],
    items: Sequence[Candidate],
    rules: Sequence[Baseline],
    thresholds: Sequence[int | None],
) -> list[JsonValue]:
    """Each rule at the coverage of ours, at the threshold of each stop from the first on."""
    table: list[JsonValue] = []
    for stop, threshold in zip(STOPS, thresholds, strict=False):
        ours = [approves(s, threshold) and s.loss for s in scores]
        n = sum(approves(s, threshold) for s in scores)
        entry: dict[str, JsonValue] = {
            "alpha": str(stop.alpha),
            "threshold": threshold,
            "approvals": n,
            "our_wrong": sum(ours),
        }
        for vetoes in (False, True):
            results: dict[str, dict[str, JsonValue]] = {}
            p_values: list[float] = []
            for rule in rules:
                order = ranking(rule, items)
                best = set((with_vetoes(order, items) if vetoes else order)[:n])
                theirs = [i in best and s.loss for i, s in enumerate(scores)]
                p_values.append(mcnemar(ours, theirs))
                results[rule.value] = {"wrong": sum(theirs), "p": p_values[-1]}
                own = own_approvals(rule, items)
                if own is not None and not vetoes:
                    results[rule.value]["own_approvals"] = len(own)
                    results[rule.value]["own_wrong"] = sum(scores[i].loss for i in own)
            for rule, adjusted in zip(rules, holm(p_values), strict=True):
                results[rule.value]["p_holm"] = adjusted
            entry["with_vetoes" if vetoes else "as_is"] = dict(results)
        table.append(entry)
    return table


def _write_rows(rows: Sequence[Row]) -> None:
    ROWS.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(ROWS, "wt", encoding="utf-8") as out:
        for row in rows:
            line = explain(row) | {
                "vetoed": row.scored.vetoed,
                "loss": row.scored.loss,
                "without_search": row.scored_plain.model_dump(mode="json"),
            }
            out.write(json.dumps(line, ensure_ascii=False) + "\n")


def _needless(rows: Sequence[Row], threshold: int) -> dict[str, JsonValue]:
    """Invoices that could be approved without loss and are held at ``threshold``, by check."""
    held = [row for row in rows if not row.scored.loss and not approves(row.scored, threshold)]
    by_check: Counter[str] = Counter()
    for row in held:
        by_check.update(
            f"{c.name.value} {c.status.value}"
            for c in row.searched.checks
            if c.status is CheckStatus.FAILED
            or (not row.scored.vetoed and c.status is CheckStatus.MISSING)
        )
        if missing := row.searched.values.missing():
            by_check.update(f"value {name} missing" for name in missing)
    return {"n": len(held), "by_check": dict(by_check.most_common())}


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval.baselines")
    parser.add_argument("--model-n", type=int, default=0, help="invoices for (b) and (c)")
    args = parser.parse_args()

    started = time.monotonic()
    rows = dev_rows()
    _write_rows(rows)
    scores = [row.scored for row in rows]
    thresholds = starts(scores)
    result: dict[str, JsonValue] = {
        "without_search": pipeline_figures(rows, [r.scored_plain for r in rows]),
        "with_set_search": pipeline_figures(rows, scores),
        "searches": sum(r.searched.link is not None for r in rows),
        "needless_holds": _needless(rows, thresholds[-1]),
    }
    checks = [row.searched.checks for row in rows]
    risks = logistic_risks(checks, [s.loss for s in scores], checks)
    unasked: list[Answered | None] = [None] * len(rows)
    rules = (Baseline.NO_FAIL, Baseline.LOGISTIC)
    result["in_sample"] = True  # (d) is trained on the rows that it is judged on
    result["all_of_dev"] = comparison(scores, candidates(rows, unasked, risks), rules, thresholds)

    if args.model_n:
        asked = rows[: args.model_n]
        requests = [
            request(
                case_json(
                    row.reading,
                    books_of(row.history.records, source_of(row.reading)),
                    row.history.received_on,
                    row.searched.link,
                )
            )
            for row in asked
        ]
        answers = ask(requests)
        cost = sum((a.cost for a in answers), Decimal(0))
        opinions: list[Answered | None] = [opinion_of(a) for a in answers]
        items = candidates(asked, opinions, risks[: len(asked)])
        result["model"] = {
            "n": len(asked),
            "in_sample": True,
            "request_hashes": [request_hash(p) for p in requests[:5]],
            "cost_usd": str(cost),
            "projected_usd_for_3000": str(cost * 3000 / len(asked)),
            "stop_reasons": dict(Counter(a.stop_reason for a in answers)),
            "output_tokens_mean": sum(a.output_tokens for a in answers) / len(asked),
            "table": comparison([r.scored for r in asked], items, tuple(Baseline), thresholds),
        }
    print(json.dumps(result, indent=1))
    print(f"{time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
