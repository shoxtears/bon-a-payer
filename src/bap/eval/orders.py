"""``python -m bap.eval.orders``: the three order searches on the challenge sets (H7).

Every method gets the invoice as it truly reads, the books, and what the file says about the
delivery. ``true_orders`` is used to score and for nothing else.

The agent answers from ``fixtures/recordings/orders/`` unless ``--live`` is given, which spends
money through the gateway and records the runs.
"""

import argparse
import asyncio
import tempfile
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import httpx
from pydantic import BaseModel, TypeAdapter

from bap.contracts import History, InvoiceDoc, InvoiceReading, Model
from bap.erp_client import world_to_erp
from bap.eval.data import SetClosed, dataset
from bap.foundry import challenge
from bap.foundry.render import render
from bap.match.case import build_case
from bap.match.normalise import reference
from bap.orders import Delivery, Method, Proposal, agent, fuzzy, set_search
from bap.orders.agent import GATEWAY, LABEL
from bap.orders.contained import HAIKU
from bap.orders.delivery import read_delivery
from bap.risk.bounds import upper
from services.erp import shapes
from services.erp.store import Store

DEV_SEEDS = range(30_000, 30_100)
RECORDINGS = Path("fixtures/recordings/orders")
REPORT = Path("reports/order_search_calibration.json")
PARALLEL = 4


@dataclass(frozen=True)
class Case:
    history: History
    doc: InvoiceDoc
    kind: str
    true_orders: tuple[str, ...]
    delivery: Delivery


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
    set: str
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


def _case(history: History, content: bytes) -> Case:
    drawn = challenge(history.seed)
    doc = history.xml or history.page
    assert doc is not None  # the contract requires one of the two
    return Case(history, doc, drawn.case, drawn.true_orders, read_delivery(content))


def cases(name: str) -> Iterator[Case]:
    if name == "dev":
        for seed in DEV_SEEDS:
            history = challenge(seed).history
            yield _case(history, render(history).content)
    else:
        # ``dataset`` refuses a closed set before anything is drawn
        for item in dataset(f"orders-{name}"):
            yield _case(item.history, item.content)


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
    )


def _without_model(method: Method, case: Case) -> Row:
    records = case.history.records
    started = time.perf_counter()
    if method is Method.FUZZY:
        found = fuzzy(case.doc, records, case.delivery)
    else:
        found = set_search(case.doc, records)
    return _row(case, found, time.perf_counter() - started)


def spent(base_url: str = GATEWAY) -> Decimal:
    """What the gateway has counted for this label, reservations included."""
    answer = httpx.get(f"{base_url}/spend", trust_env=False).raise_for_status().json()
    mine = TypeAdapter(dict[str, Decimal]).validate_python(answer["by_label"].get(LABEL, {}))
    return sum(mine.values(), Decimal(0))


class OverLimit(Exception):
    pass


async def _with_agent(
    chosen: Sequence[Case], model: str, folder: Path, *, live: bool, limit: Decimal
) -> list[Row]:
    slots = asyncio.Semaphore(PARALLEL)

    async def one(case: Case) -> Row:
        file = folder / f"{case.history.seed}.json"
        async with slots:
            run_live = live and not file.exists()  # a recorded run is not paid for twice
            if run_live and (so_far := spent()) >= limit:
                raise OverLimit(f"{so_far} USD spent under {LABEL}, the limit is {limit}")
            supplier = _supplier(case)
            with tempfile.TemporaryDirectory(prefix="bap-erp-") as books:
                db = Path(books) / "erp.sqlite3"
                _load(db, case.history)
                found = await agent(
                    case.doc,
                    supplier,
                    db,
                    delivery=case.delivery,
                    model=model,
                    record=file if run_live else None,
                    replay=None if run_live else file,
                )
        return _row(case, found, found.latency)

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(one(case)) for case in chosen]
    return [task.result() for task in tasks]


def _supplier(case: Case) -> str:
    """The supplier as the checks identify it, from what the invoice shows."""
    found = build_case(
        InvoiceReading(page=case.doc), case.history.records, case.history.received_on, None
    ).supplier
    assert found is not None  # every challenge invoice names its supplier
    return found.supplier_id


def _load(db: Path, history: History) -> None:
    store = Store(db)
    store.load(shapes.World.model_validate(world_to_erp(history.records)))
    store.close()


def _print(results: Results) -> None:
    print(f"set {results.set}, agent model {results.model}")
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
    parser.add_argument("--methods", nargs="+", default=list(Method), type=Method)
    parser.add_argument("--model", default=HAIKU, help="the model of the agent")
    parser.add_argument("--first", type=int, help="only the first cases of the set")
    parser.add_argument("--live", action="store_true", help="call the model and record")
    parser.add_argument("--limit-usd", type=Decimal, default=Decimal("1.80"))
    parser.add_argument("--out", type=Path, help="the results as JSON")
    args = parser.parse_args(argv)

    try:
        stream = cases(args.set)
        chosen = [case for _, case in zip(range(args.first or 10_000), stream, strict=False)]
    except SetClosed as closed:
        parser.exit(2, f"{closed}\n")
    rows: dict[Method, list[Row]] = {}
    for method in args.methods:
        if method is Method.AGENT:
            folder = RECORDINGS / args.set / args.model
            run = _with_agent(chosen, args.model, folder, live=args.live, limit=args.limit_usd)
            rows[method] = asyncio.run(run)
        else:
            rows[method] = [_without_model(method, case) for case in chosen]
    results = Results(
        set=args.set,
        model=args.model,
        summaries={m: summarise(r) for m, r in rows.items()},
        rows=[row for r in rows.values() for row in r],
    )
    out = args.out or (REPORT if args.set == "calibration" else None)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(results.model_dump_json(indent=1) + "\n")
    _print(results)


if __name__ == "__main__":
    main()
