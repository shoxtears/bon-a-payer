"""``python -m bap.eval.orders``: the three order searches on the challenge sets (H7).

Every method gets the invoice, the books and what the file says about the delivery. With
``--reading system`` the invoice is what the frozen extraction arm read, which is what decides
H7; an unidentified supplier then counts as "none" for every method and starts no agent. With
``--reading true`` it is the invoice as it truly reads. ``true_orders`` is used to score and for
nothing else.

The agent answers from ``fixtures/recordings/orders/`` unless ``--live`` is given, which spends
money through the gateway and records the runs.
"""

import argparse
import asyncio
import tempfile
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import httpx
from pydantic import BaseModel, TypeAdapter

from bap.contracts import History, InvoiceDoc, InvoiceReading, Model, Records
from bap.erp_client import world_to_erp
from bap.eval import arms, data, readings
from bap.eval.arms import cached_words
from bap.eval.freeze import Refused
from bap.eval.results import CONFIRMATORY, REHEARSAL, Area, Run
from bap.foundry import challenge
from bap.foundry.render import render
from bap.match.case import build_case
from bap.match.normalise import reference
from bap.orders import Delivery, Method, Proposal, agent, fuzzy, set_search
from bap.orders.agent import GATEWAY, LABEL
from bap.orders.contained import HAIKU
from bap.orders.delivery import read_delivery
from bap.pipeline import books_of, read_invoice, source_of, supplier_of
from bap.risk.bounds import upper
from services.erp import shapes
from services.erp.store import Store

DEV_SEEDS = range(30_000, 30_100)
RECORDINGS = Path("fixtures/recordings/orders")
PARALLEL = 4


@dataclass(frozen=True)
class Case:
    history: History
    doc: InvoiceDoc
    kind: str
    true_orders: tuple[str, ...]
    delivery: Delivery
    records: Records
    """The books as the methods get them."""
    supplier: str | None


class Row(Model):
    seed: int
    kind: str
    method: str
    true_orders: tuple[str, ...]
    proposed: tuple[str, ...]
    cost: Decimal
    latency: float
    turns: int
    evidence: tuple[str, ...] = ()
    identified: bool = True
    """False when no supplier was identified, and no method ran."""

    @property
    def exact(self) -> bool:
        return {reference(n) for n in self.proposed} == {reference(n) for n in self.true_orders}


class Summary(Model):
    cases: int
    exact: int
    proposed: int
    wrong: int
    """Proposed sets that are not the true one."""
    wrong_upper_95: float
    """Exact one-sided bound on the share of wrong sets among proposed ones."""
    abstained: int
    mean_cost: Decimal
    mean_latency: float
    mean_turns: float


class Results(BaseModel):
    run: Run
    set: str
    reading: str
    model: str
    summaries: dict[str, dict[str, Summary]]
    """Method, then case kind."""
    rows: list[Row]


def _summary(rows: Sequence[Row]) -> Summary:
    proposed = [r for r in rows if r.proposed]
    wrong = sum(not r.exact for r in proposed)
    return Summary(
        cases=len(rows),
        exact=sum(r.exact for r in rows),
        proposed=len(proposed),
        wrong=wrong,
        wrong_upper_95=round(upper(wrong, len(proposed)), 4),
        abstained=len(rows) - len(proposed),
        mean_cost=(sum((r.cost for r in rows), Decimal(0)) / len(rows)).quantize(Decimal("1e-6")),
        mean_latency=round(sum(r.latency for r in rows) / len(rows), 3),
        mean_turns=round(sum(r.turns for r in rows) / len(rows), 2),
    )


def summarise(rows: Sequence[Row]) -> dict[str, Summary]:
    """One row for all cases, one per case kind, and one for the cases where no set fits."""
    groups: dict[str, list[Row]] = {"all": list(rows)}
    for row in rows:
        groups.setdefault(row.kind, []).append(row)
        if not row.true_orders:
            groups.setdefault("no set fits", []).append(row)
    return {name: _summary(group) for name, group in groups.items()}


def _items(name: str, area: Area) -> list[data.Item]:
    """The files of the cases. In a rehearsal the dev seeds are split by parity."""
    if not area.rehearsal:
        return readings.items_of(f"orders-{name}", area)
    seeds = [s for s in DEV_SEEDS if name == "dev" or s % 2 == readings.HALVES[name]]
    items: list[data.Item] = []
    for seed in seeds:
        history = challenge(seed).history
        content = render(history).content
        items.append(data.Item(history, content, data.sha256(content)))
    return items


def _case(
    item: data.Item, delivery: Delivery, records: Records, doc: InvoiceDoc, supplier: str | None
) -> Case:
    drawn = challenge(item.history.seed)
    return Case(item.history, doc, drawn.case, drawn.true_orders, delivery, records, supplier)


def _true_case(item: data.Item, delivery: Delivery) -> Case:
    history = item.history
    doc = history.xml or history.page
    assert doc is not None  # the contract requires one of the two
    found = build_case(InvoiceReading(page=doc), history.records, history.received_on, None)
    assert found.supplier is not None  # every challenge invoice names its supplier
    return _case(item, delivery, history.records, doc, found.supplier.supplier_id)


def cases(name: str, area: Area, reading: str, *, label: str, first: int | None) -> list[Case]:
    items = _items(name, area)[:first]
    with ProcessPoolExecutor(readings.WORKERS) as pool:
        deliveries = list(pool.map(read_delivery, [i.content for i in items]))
    if reading == "true":
        return [_true_case(i, d) for i, d in zip(items, deliveries, strict=True)]
    tag = f"{'rehearsal-' if area.rehearsal else ''}orders-{name}"
    pages = readings.read_pages(items, label=label, pending=arms.ANSWERS / f"pending-{tag}.json")
    found: list[Case] = []
    for item, delivery in zip(items, deliveries, strict=True):
        history = item.history
        page = pages.get(history.history_id)
        read = read_invoice(item.content, page and page.doc, history.records, cached_words)
        doc = source_of(read)
        books = books_of(history.records, doc)
        found.append(_case(item, delivery, books, doc, supplier_of(doc, books.suppliers)))
    return found


def _row(case: Case, found: Proposal, latency: float) -> Row:
    return Row(
        seed=case.history.seed,
        kind=case.kind,
        method=found.method,
        true_orders=case.true_orders,
        proposed=found.order_numbers,
        cost=found.cost,
        latency=round(latency, 3),
        turns=found.turns,
        evidence=found.evidence,
        identified=case.supplier is not None,
    )


def _without_model(method: Method, case: Case) -> Row:
    records = case.records
    if case.supplier is None:
        return _row(case, Proposal(method=method), 0.0)
    started = time.perf_counter()
    if method is Method.FUZZY:
        found = fuzzy(case.doc, records, case.delivery)
    else:
        found = set_search(case.doc, records)
    return _row(case, found, time.perf_counter() - started)


def spent(base_url: str = GATEWAY, label: str = LABEL) -> Decimal:
    """What the gateway has counted for this label, reservations included."""
    answer = httpx.get(f"{base_url}/spend", trust_env=False).raise_for_status().json()
    mine = TypeAdapter(dict[str, Decimal]).validate_python(answer["by_label"].get(label, {}))
    return sum(mine.values(), Decimal(0))


class OverLimit(Exception):
    pass


async def _with_agent(
    chosen: Sequence[Case], model: str, folder: Path, *, live: bool, limit: Decimal, label: str
) -> list[Row]:
    slots = asyncio.Semaphore(PARALLEL)

    async def one(case: Case) -> Row:
        file = folder / f"{case.history.seed}.json"
        supplier = case.supplier
        if supplier is None:
            return _row(case, Proposal(method=Method.AGENT), 0.0)
        async with slots:
            run_live = live and not file.exists()  # a recorded run is not paid for twice
            if run_live and (so_far := spent(label=label)) >= limit:
                raise OverLimit(f"{so_far} USD spent under {label}, the limit is {limit}")
            with tempfile.TemporaryDirectory(prefix="bap-erp-") as books:
                db = Path(books) / "erp.sqlite3"
                _load(db, case.history)
                found = await agent(
                    case.doc,
                    supplier,
                    db,
                    delivery=case.delivery,
                    model=model,
                    label=label,
                    record=file if run_live else None,
                    replay=None if run_live else file,
                )
        return _row(case, found, found.latency)

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(one(case)) for case in chosen]
    return [task.result() for task in tasks]


def _load(db: Path, history: History) -> None:
    store = Store(db)
    store.load(shapes.World.model_validate(world_to_erp(history.records)))
    store.close()


def _print(results: Results) -> None:
    print(f"set {results.set}, reading {results.reading}, agent model {results.model}")
    print("method      cases kind            exact  proposed wrong abstain  USD/case   s  turns")
    for method, kinds in results.summaries.items():
        for kind, s in kinds.items():
            print(
                f"{method:11} {s.cases:5} {kind:15} {s.exact:5} {s.proposed:9} {s.wrong:5} "
                f"{s.abstained:7}  {s.mean_cost:8} {s.mean_latency:5.1f} {s.mean_turns:5.1f}"
            )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval.orders")
    parser.add_argument("--set", default="dev", choices=("dev", "calibration", "test"))
    parser.add_argument("--reading", default="true", choices=("system", "true"))
    parser.add_argument("--methods", nargs="+", default=list(Method), type=Method)
    parser.add_argument("--model", default=HAIKU, help="the model of the agent")
    parser.add_argument("--first", type=int, help="only the first cases of the set")
    parser.add_argument("--live", action="store_true", help="call the model and record")
    parser.add_argument("--limit-usd", type=Decimal, default=Decimal("1.80"))
    parser.add_argument("--label", default=LABEL, help="of the calls at the gateway")
    parser.add_argument("--rehearsal", action="store_true", help="dev cases in place of the set")
    parser.add_argument("--out", type=Path, help="the results as JSON")
    args = parser.parse_args(argv)

    area = REHEARSAL if args.rehearsal or args.set == "dev" else CONFIRMATORY
    try:
        chosen = cases(args.set, area, args.reading, label=args.label, first=args.first)
    except Refused as refused:
        parser.exit(2, f"{refused}\n")
    source = "dev" if area.rehearsal else args.set
    recordings = RECORDINGS / (source if args.reading == "true" else f"{source}-system")
    if area.rehearsal and args.reading == "system":  # not evidence, so not committed
        recordings = area.reports.parent / "recordings" / "orders"
    rows: dict[Method, list[Row]] = {}
    for method in args.methods:
        if method is Method.AGENT:
            run = _with_agent(
                chosen,
                args.model,
                recordings / args.model,
                live=args.live,
                limit=args.limit_usd,
                label=args.label,
            )
            rows[method] = asyncio.run(run)
        else:
            rows[method] = [_without_model(method, case) for case in chosen]
    every = [row for r in rows.values() for row in r]
    header = readings.run_header(
        area,
        [
            readings.set_info(
                f"orders-{args.set}",
                area,
                ["ok" if c.supplier else "unidentified_supplier" for c in chosen],
            )
        ],
        sum((row.cost for row in every), Decimal(0)),
        [row.latency for row in every if row.method == Method.AGENT],
    )
    results = Results(
        run=header,
        set=args.set,
        reading=args.reading,
        model=args.model,
        summaries={m: summarise(r) for m, r in rows.items()},
        rows=every,
    )
    suffix = "" if args.reading == "system" else "_true"
    written = area.reports / f"order_search_{args.set}{suffix}.json"
    if out := args.out or (None if args.set == "dev" else written):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(results.model_dump_json(indent=1) + "\n")
    _print(results)


if __name__ == "__main__":
    main()
