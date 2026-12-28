"""``python -m bap.eval.readings <set>``: read every invoice of a set and judge it.

The page is read by the frozen arm with the router's requests, in batches through the gateway.
Answers are stored under ``var/answers`` by the hash of the request, so a run that stopped goes
on where it was and nothing is paid twice. ``--rehearsal`` takes a half of dev in place of the
set, and on the stand-in for test also asks baselines (b) and (c).
"""

import argparse
import os
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from statistics import median

import anthropic
import httpx
from pydantic import TypeAdapter

from bap.contracts import History
from bap.eval import arms, baselines, binding, data, freeze, results
from bap.eval import open as access
from bap.eval.arms import cached_words
from bap.eval.judge import Scored, broken_rules, differing_values
from bap.extract.arms import HAIKU, PageReading, request_hash
from bap.extract.router import Router
from bap.orders.agent import GATEWAY
from bap.pipeline import books_of, source_of
from bap.read.container import open_file
from bap.read.xml import UnreadableInvoice
from bap.verify import verify

WORKERS = int(os.environ.get("BAP_WORKERS", "4"))
"""Processes that read pages beside this one. Fewer on a machine that is short of memory."""
HALVES = {"calibration": 0, "test": 1}
"""Rehearsal: dev seeds by parity stand in for the two sets. Other sets use the test half."""
RERUNS = ("calibration", "test", "shift-heldout")
"""Sets whose page answers version 1 paid for. Version 2 reads them from those and sends
nothing (protocol section 8)."""
CAP_USD = Decimal(40)
# USD per request at batch price, measured on dev (task 11 and 13b). For the projection only.
RATES = {"llm-text": Decimal("0.00018"), "llm-vision": Decimal("0.00021")}
BASELINE_RATE = Decimal("0.0008")
REHEARSAL_OPINIONS = 20
"""The rehearsal asks (b) and (c) only about a handful: the first dev invoices of its stand-in
for test. The others count as held."""


class OverCap(Exception):
    pass


def items_of(
    name: str, area: results.Area, require: Callable[[str], None] | None = None
) -> list[data.Item]:
    """The invoices of a set. A confirmatory set has to be opened; a rehearsal reads dev."""
    if area.rehearsal:
        half = HALVES.get(name, 1)
        return [i for i in data.dataset("dev") if name == "dev" or i.history.seed % 2 == half]
    if name != "dev":
        (require or partial(access.require_open, version=area.version))(name)
    return list(data.dataset(name))


def set_info(
    name: str, area: results.Area, statuses: Sequence[str], root: Path = Path()
) -> results.SetInfo:
    hashes = ("", "")  # the dev cases of the order search have no manifest
    if not (area.rehearsal and name.startswith("orders-")):
        stored = "dev" if area.rehearsal else name
        path = data.MANIFESTS / f"{stored}.json"
        manifest = data.Manifest.model_validate_json(path.read_text())
        hashes = (manifest.sha256, manifest.history_sha256)
    opened = [] if area.rehearsal else access.openings(name, root, area.version)
    return results.SetInfo(
        name=f"dev, stand-in for {name}" if area.rehearsal and name != "dev" else name,
        sha256=hashes[0],
        history_sha256=hashes[1],
        invoices=len(statuses),
        openings=len(opened),
        again=tuple(o.again for o in opened if o.again),
        statuses=dict(Counter(statuses)),
    )


def run_header(
    area: results.Area,
    sets: Sequence[results.SetInfo],
    cost: Decimal,
    latencies: Sequence[float] = (),
) -> results.Run:
    """What every report file says about itself."""
    now = freeze.current()
    try:
        frozen = None if area.rehearsal else freeze.load(version=area.version).git_commit
    except freeze.Refused:
        frozen = None
    status = freeze.git(Path(), "status", "--porcelain", "--", *freeze.PATHS)
    return results.Run(
        written=datetime.now(UTC),
        git_commit=now.git_commit,
        dirty=bool(status.strip()),
        frozen_commit=frozen,
        models=now.models,
        prompt_sha256=now.prompts,
        seed=baselines.SEED,
        cost_usd=cost,
        latency_s=median(latencies) if latencies else None,
        sets=tuple(sets),
        rehearsal=area.rehearsal,
    )


def client(label: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(
        base_url=GATEWAY, api_key="dummy", default_headers={"x-bap-label": label}
    )


def committed_usd() -> Decimal:
    """What the gateway has settled and reserved, of its cap of 40 USD."""
    answer = httpx.get(f"{GATEWAY}/spend", trust_env=False).raise_for_status().json()
    found = TypeAdapter(dict[str, object]).validate_python(answer)
    return Decimal(str(found["settled_usd"])) + Decimal(str(found["reserved_usd"]))


def _project(what: str, requests: int, expected: Decimal) -> None:
    """Say what is about to be spent, and stop if the total would pass the cap."""
    print(f"{what}: {requests} requests to send, about {expected:.2f} USD", flush=True)
    if requests and committed_usd() + expected > CAP_USD:
        raise OverCap(f"{what} would take the total past {CAP_USD} USD")


def _readable(content: bytes) -> bool:
    try:
        return open_file(content).media_type == "application/pdf"
    except UnreadableInvoice:
        return False


def read_pages(
    items: Sequence[data.Item], *, label: str, pending: Path, send: bool = True
) -> dict[str, PageReading]:
    """The page reading of every PDF by history id, from stored answers and from batches."""
    pdfs = [i for i in items if _readable(i.content)]
    with ProcessPoolExecutor(WORKERS) as pool:
        list(pool.map(cached_words, [i.content for i in pdfs], chunksize=4))
    api = client(label)
    router = Router(api, words=cached_words)
    chosen = [router.arm_for(i.content) for i in pdfs]
    requests = [arm.request(i.content) for arm, i in zip(chosen, pdfs, strict=True)]
    keys = [request_hash(p) for p in requests]
    unique = dict(zip(keys, requests, strict=True))
    absent = set(arms.missing(unique))
    if absent and not send:
        raise LookupError(f"{len(absent)} requests have no stored answer")
    expected = sum(
        (RATES[arm.name] for arm, key in zip(chosen, keys, strict=True) if key in absent),
        Decimal(0),
    )
    _project("page readings", len(absent), expected)
    answers = arms.answered(api, unique, pending)
    return {
        i.history.history_id: arm.read(i.content, answers[key])
        for arm, i, key in zip(chosen, pdfs, keys, strict=True)
    }


def pipeline_rows(
    items: Sequence[data.Item], pages: Mapping[str, PageReading]
) -> list[baselines.Row | None]:
    """Every invoice through ``baselines.judge_one``. None for a file that cannot be read."""
    judged: list[baselines.Row | None] = []
    for position, item in enumerate(items):
        page = pages.get(item.history.history_id)
        try:
            judged.append(baselines.judge_one(position, item, page and page.doc))
        except UnreadableInvoice:
            judged.append(None)
    return judged


def _errors(
    history: History, row: baselines.Row
) -> tuple[dict[str, results.ErrorSeen], dict[str, str]]:
    page = row.reading.page
    if history.page is None or page is None:
        return {}, {}
    flagged = binding.flags(row.reading.bindings)
    wrong = {
        path: results.ErrorSeen(outcome=str(outcome), caught=binding.caught(path, page, flagged))
        for path, outcome in binding.errors(history.page, page).items()
    }
    return wrong, {path: str(status) for path, status in flagged.items()}


def _swaps(history: History, content: bytes, row: baselines.Row) -> dict[str, bool]:
    """Injected mistakes, on readings without a real one."""
    page = row.reading.page
    if history.page is None or page is None or binding.errors(history.page, page):
        return {}
    words = cached_words(content)
    found: dict[str, bool] = {}
    for name, changed, paths in binding.swaps(page, words):
        flagged = binding.flags(verify(changed, words, history.xml, history.records))
        found[name] = any(path in flagged for path in paths)
    return found


def _unreadable(history: History) -> Scored:
    """Held at every threshold."""
    policy = bool(broken_rules(history))
    return Scored(
        approved=(),
        vetoed=True,
        score=0,
        loss=True,
        loss_policy=policy,
        loss_orders=True,
        loss_values=True,
        loss_booking=False,
    )


def invoice_row(
    position: int,
    item: data.Item,
    row: baselines.Row | None,
    page: PageReading | None,
    opinion: baselines.Answered | None = None,
    opinion_cost: Decimal = Decimal(0),
) -> results.InvoiceRow:
    history = item.history
    truth = history.xml or history.page
    assert truth is not None
    errors, flags = _errors(history, row) if row else ({}, {})
    link = row.searched.link if row else None
    request = row.searched.request if row else None
    status = page.status if page else "xml_only"
    return results.InvoiceRow(
        history_id=history.history_id,
        seed=history.seed,
        position=position,
        file_format=history.file_format,
        layout=history.layout,
        tags=history.tags,
        supplier_id=history.records.suppliers[0].supplier_id,
        gross=truth.total_gross.value,
        status=status if row else "unreadable",
        checks=row.searched.checks if row else (),
        scored=row.scored if row else _unreadable(history),
        broken_rules=broken_rules(history),
        differing=tuple(differing_values(history, row.searched)) if row else (),
        posted_orders=request.order_numbers if request else (),
        header=row.searched.values if row else None,
        request=request,
        unbooked=row.searched.unbooked if row else (),
        true_orders=history.billed_orders,
        link=link.reason if link else None,
        errors=errors,
        flags=flags,
        swaps=_swaps(history, item.content, row) if row else {},
        values=baselines.document(source_of(row.reading)) if row else None,
        opinion=opinion,
        cost=(page.cost if page else Decimal(0)) + opinion_cost,
        latency=page.latency if page else None,
    )


def opinions(
    rows: Sequence[baselines.Row | None], *, label: str, pending: Path, send: bool = True
) -> list[tuple[baselines.Answered | None, Decimal]]:
    """What the model of baselines (b) and (c) says about each invoice, and what it cost.
    Without ``send``, an invoice whose request has no stored answer gets no opinion.
    """
    requests = [
        None
        if row is None
        else baselines.request(
            baselines.case_json(
                row.reading,
                books_of(row.history.records, source_of(row.reading)),
                row.history.received_on,
                row.searched.link,
            )
        )
        for row in rows
    ]
    if not send:
        stored = [r if r and not arms.missing([request_hash(r)]) else None for r in requests]
        print(f"baselines (b) and (c): {sum(r is not None for r in stored)} stored answers")
        requests = stored
    asked = [r for r in requests if r is not None]
    absent = arms.missing({request_hash(p) for p in asked})
    _project("baselines (b) and (c)", len(absent), BASELINE_RATE * len(absent))
    answers = iter(baselines.ask(asked, label=label, pending=pending))
    found: list[tuple[baselines.Answered | None, Decimal]] = []
    for request in requests:
        if request is None:
            found.append((None, Decimal(0)))
        else:
            answer = next(answers)
            found.append((baselines.opinion_of(answer), answer.cost))
    return found


def judged_rows(
    name: str, items: Sequence[data.Item], area: results.Area, *, label: str, send: bool
) -> list[results.InvoiceRow]:
    """Read and judge the invoices of a set. Without ``send`` only stored answers count."""
    tag = f"{'rehearsal-' if area.rehearsal else ''}{name}"
    pages = read_pages(items, label=label, pending=arms.ANSWERS / f"pending-{tag}.json", send=send)
    judged = pipeline_rows(items, pages)
    said: list[tuple[baselines.Answered | None, Decimal]] = [(None, Decimal(0))] * len(items)
    # (b) and (c) belong to H2, which version 2 does not test again
    if name == "test" and area.version == 1:
        pending = arms.ANSWERS / f"pending-{tag}-baselines.json"
        asked = judged
        if area.rehearsal:
            first = data.DEV_FIRST_SEED + REHEARSAL_OPINIONS
            asked = [r if r and r.history.seed < first else None for r in judged]
        said = opinions(asked, label=label, pending=pending, send=send)
    rows = [
        invoice_row(position, item, row, pages.get(item.history.history_id), *opinion)
        for position, (item, row, opinion) in enumerate(zip(items, judged, said, strict=True))
    ]
    return rows


def may_send(name: str, area: results.Area) -> bool:
    """Whether reading a set may cost money."""
    return area.rehearsal or area.version == 1 or name not in RERUNS


def read_set(
    name: str, area: results.Area, *, label: str, send: bool = True
) -> list[results.InvoiceRow]:
    """Read, judge and write ``runs/<set>.jsonl.gz``."""
    rows = judged_rows(name, items_of(name, area), area, label=label, send=send)
    results.write_rows(area.runs / f"{name}.jsonl.gz", rows)
    return rows


def verify_dev() -> None:
    """Dev through this module and through ``baselines.dev_rows`` must give the same rows."""
    items = items_of("dev", results.CONFIRMATORY)
    pending = arms.ANSWERS / "pending-verify.json"
    pages = read_pages(items, label="rehearsal", pending=pending, send=False)
    ours = pipeline_rows(items, pages)
    theirs = baselines.dev_rows()
    differ = [
        row.history.seed
        for row, mine in zip(theirs, ours, strict=True)
        if mine is None
        or (mine.reading, mine.plain, mine.searched, mine.scored_plain, mine.scored)
        != (row.reading, row.plain, row.searched, row.scored_plain, row.scored)
    ]
    print(f"dev: {len(theirs)} invoices, {len(differ)} rows differ {differ[:10]}")
    if differ:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval.readings")
    parser.add_argument("set", nargs="?", choices=[n for n in data.SIZES if "orders" not in n])
    parser.add_argument("--rehearsal", action="store_true", help="a half of dev stands in")
    parser.add_argument("--no-calls", action="store_true", help="stored answers only")
    parser.add_argument("--version", type=int, choices=(1, 2), default=2)
    parser.add_argument("--verify-dev", action="store_true", help="compare with baselines")
    args = parser.parse_args()
    started = time.monotonic()
    if args.verify_dev:
        verify_dev()
    else:
        if args.set is None or args.set == "redteam":
            parser.error("name a set; the red team has its own command")
        area = results.area_of(args.version, args.rehearsal)
        label = "rehearsal" if area.rehearsal else f"confirm-{args.set}"
        try:
            send = may_send(args.set, area) and not args.no_calls
            rows = read_set(args.set, area, label=label, send=send)
        except (freeze.Refused, OverCap, LookupError, data.SetClosed) as stop:
            parser.exit(2, f"{stop}\n")
        cost = sum((r.cost for r in rows), Decimal(0))
        print(f"{len(rows)} invoices, {dict(Counter(r.status for r in rows))}, {cost} USD")
        print(f"model of the page: {HAIKU}; vetoed {sum(r.scored.vetoed for r in rows)}")
    print(f"{time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
