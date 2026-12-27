"""One company's year: shared suppliers whose orders, prices and habits persist.

Errors are correlated here: a few suppliers cause most of them, and mostly of one kind.
"""

import random
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from bap.contracts import (
    BankAccount,
    GoodsReceipt,
    History,
    OrderStatus,
    PurchaseOrder,
    RegisteredInvoice,
)
from bap.foundry import corrupt, wordlists
from bap.foundry import identifiers as ids
from bap.foundry.kinds import Oddity, Problem
from bap.foundry.spec import CLEAN
from bap.foundry.world import (
    INVOICE_STYLES,
    ORDER_STYLES,
    Plan,
    Position,
    Profile,
    apply_problem,
    build,
    draw_plan,
    price_list,
    supplier_record,
)

SUPPLIERS = 40
FIRST_SUPPLIER = 30_000_000  # after the suppliers of single histories and challenges
INVOICES_PER_MONTH = (95, 105)
CARELESS_SHARE = 0.2
PROBLEM_RATE = {True: 0.6, False: 0.1}  # careless or not; 0.2 on average
FAVOURITE_SHARE = 0.7  # of a supplier's problems are of its own kind
DUPLICATES = (Problem.EXACT_DUPLICATE, Problem.REISSUED_DUPLICATE)


@dataclass
class _Supplier:
    profile: Profile
    habits: Plan
    trading: bool
    weight: int  # how often it sends invoices
    problem_rate: float
    favourite: Problem
    sent: int = 0
    orders: list[PurchaseOrder] = field(default_factory=list[PurchaseOrder])
    receipts: list[GoodsReceipt] = field(default_factory=list[GoodsReceipt])
    invoices: list[RegisteredInvoice] = field(default_factory=list[RegisteredInvoice])


def _supplier(rng: random.Random, seed: int, rank: int, careless: bool) -> _Supplier:
    habits = draw_plan(rng.randrange(10**12), CLEAN)
    # Identifiers far from those of single histories.
    identity = FIRST_SUPPLIER + seed * SUPPLIERS + rank
    record = supplier_record(rng, identity, habits.country)
    core = f"{rank:07d}"
    accounts = tuple(
        BankAccount(
            iban=ids.fictitious_iban(rng, habits.country, core, n), valid_from=date(2022, 1, 1)
        )
        for n in range(2 if rng.random() < CLEAN.several_accounts else 1)
    )
    normal = [a for a in wordlists.ARTICLES if a[4] in ("5.5", "20")]
    other = [a for a in wordlists.ARTICLES if a[4] not in ("5.5", "20")]
    measured = [a for a in other if a[0] != "piece"]
    articles = rng.sample(normal, 50) + measured
    articles += rng.sample([a for a in other if a not in measured], 4)
    profile = Profile(
        supplier=record.model_copy(update={"accounts": accounts}),
        price_list=tuple(price_list(rng, articles, habits.country != "FR")),
        order_style=rng.choice(ORDER_STYLES),
        invoice_style=rng.choice(INVOICE_STYLES),
    )
    return _Supplier(
        profile=profile,
        habits=habits,
        trading=rng.random() < CLEAN.trading_name,
        weight=rng.randint(2, 4),
        problem_rate=PROBLEM_RATE[careless],
        favourite=rng.choice(tuple(Problem)),
    )


def _plan(rng: random.Random, seed: int, supplier: _Supplier) -> Plan:
    """This invoice's oddities, with the supplier's habits."""
    habits = supplier.habits
    drawn = draw_plan(seed, CLEAN)
    oddities = set(drawn.oddities) - {
        Oddity.BANK_CHANGE,
        Oddity.SEVERAL_ACCOUNTS,
        Oddity.TRADING_NAME,
        Oddity.UNUSUAL_VAT,
    }
    if habits.country != "FR" or Oddity.UNUSUAL_VAT in drawn.oddities:
        oddities.add(Oddity.UNUSUAL_VAT)
    if len(supplier.profile.supplier.accounts) > 1 and not habits.no_bank_account:
        oddities.add(Oddity.SEVERAL_ACCOUNTS)
    if supplier.trading and not habits.no_supplier_ids:
        oddities.add(Oddity.TRADING_NAME)
    problem = None
    if rng.random() < supplier.problem_rate:
        own = rng.random() < FAVOURITE_SHARE
        problem = supplier.favourite if own else rng.choice(tuple(Problem))
    return replace(
        habits,
        problem=problem,
        oddities=frozenset(oddities),
        # A typing error happens to one invoice; leaving the number out is a habit.
        mistyped_order_number=drawn.mistyped_order_number and not habits.no_order_number,
    )


def _case(rng: random.Random, seed: int, supplier: _Supplier, arrival: date) -> History:
    plan = _plan(rng, seed, supplier)
    # A second copy arrives some weeks after the first one.
    first_arrival = arrival - timedelta(days=40 if plan.problem in DUPLICATES else 0)
    position = Position(
        received_on=first_arrival,
        first_order=100 + 10 * supplier.sent,
        first_invoice=1 + 20 * supplier.sent,
        taken_orders=frozenset(o.number for o in supplier.orders),
    )
    clean = build(seed, plan, supplier.profile, position)
    own = clean.records
    receipts = [
        r.model_copy(update={"number": f"GR-{supplier.sent:04d}-{r.number[-2:]}"})
        for r in own.receipts
    ]
    records = own.model_copy(
        update={
            "orders": (*supplier.orders, *own.orders),
            "receipts": (*supplier.receipts, *receipts),
            "invoices": (*supplier.invoices, *own.invoices),
        }
    )
    clean = clean.model_copy(update={"records": records})

    supplier.sent += 1
    # Orders of earlier invoices are dealt with, whether posted or settled by a person.
    supplier.orders += [o.model_copy(update={"status": OrderStatus.CLOSED}) for o in own.orders]
    supplier.receipts += receipts
    supplier.invoices += own.invoices
    if plan.problem is None:
        supplier.invoices.append(corrupt.registered(clean))
        return clean
    held = apply_problem(plan.problem, clean, rng)
    return held.model_copy(update={"received_on": arrival})


def stream(seed: int, months: int = 12) -> list[History]:
    """About 100 invoices a month from 40 suppliers, in the order they arrive."""
    rng = random.Random(f"stream:{seed}")  # noqa: S311
    careless = [i < SUPPLIERS * CARELESS_SHARE for i in range(SUPPLIERS)]
    rng.shuffle(careless)
    suppliers = [_supplier(rng, seed, rank, c) for rank, c in enumerate(careless)]
    weights = [s.weight for s in suppliers]

    year: list[History] = []
    for month in range(months):
        first = date(2026 + month // 12, month % 12 + 1, 1)
        days = sorted(rng.randrange(28) for _ in range(rng.randint(*INVOICES_PER_MONTH)))
        for day in days:
            number = len(year)
            supplier = rng.choices(suppliers, weights)[0]
            history = _case(rng, seed * 100_000 + number, supplier, first + timedelta(days=day))
            year.append(history.model_copy(update={"history_id": f"S{seed}-{number:05d}"}))
    return year
