import random
from collections import Counter
from decimal import Decimal
from functools import cache
from math import sqrt

import pytest

from bap.contracts import FileFormat, History, InvoiceDoc, Unit
from bap.foundry import (
    CLEAN,
    MAIN,
    SHIFT_HELDOUT,
    SHIFT_LAYOUTS,
    SHIFT_PRICES,
    HeldOut,
    Problem,
    corrupt,
    forced,
    generate,
    heldout,
    oracle,
)

SEEDS = 200


@cache
def _pairs(problem: Problem) -> tuple[tuple[History, History], ...]:
    pairs: list[tuple[History, History]] = []
    for seed in range(SEEDS):
        clean = generate(seed, CLEAN)
        rng = random.Random(seed)  # noqa: S311
        pairs.append((clean, corrupt.apply(problem, clean, rng)))
    return tuple(pairs)


def _docs(history: History) -> list[InvoiceDoc]:
    return [doc for doc in (history.page, history.xml) if doc is not None]


@pytest.mark.parametrize("problem", list(Problem))
def test_each_problem_changes_should_approve(problem: Problem) -> None:
    for clean, bad in _pairs(problem):
        assert oracle(clean).should_approve
        truth = oracle(bad)
        assert not truth.should_approve, bad.seed
        assert truth.problems == (problem,), (bad.seed, truth)


def test_oddities_do_not() -> None:
    seen: set[str] = set()
    for seed in range(2000):
        history = generate(seed, CLEAN)
        assert oracle(history).problems == ()
        seen.update(t for t in history.tags if t.startswith("oddity:"))
    assert len(seen) == 15


def test_generate_applies_the_planned_problem() -> None:
    for seed in range(1500):
        history = generate(seed)
        planned = [t.removeprefix("problem:") for t in history.tags if t.startswith("problem:")]
        assert [str(p) for p in oracle(history).problems] == planned, seed


@pytest.mark.parametrize("kind", [*Problem, *HeldOut])
def test_one_kind_can_be_forced(kind: Problem | HeldOut) -> None:
    for seed in range(20):
        history = generate(seed, forced(MAIN, kind))
        assert f"problem:{kind}" in history.tags
        assert oracle(history).problems == (kind,)


def test_cumulative_overbilling_needs_the_history() -> None:
    for _, bad in _pairs(Problem.CUMULATIVE_OVERBILLING):
        records = bad.records.model_copy(update={"invoices": ()})
        assert oracle(bad.model_copy(update={"records": records})).should_approve, bad.seed


def test_problem_rate() -> None:
    count = 4000
    kinds: Counter[str] = Counter()
    formats: Counter[FileFormat] = Counter()
    for seed in range(count):
        history = generate(seed)
        kinds.update(t for t in history.tags if t.startswith("problem:"))
        formats[history.file_format] += 1

    def near(observed: int, rate: float, of: int) -> bool:
        return abs(observed / of - rate) <= 4 * sqrt(rate * (1 - rate) / of)

    total = sum(kinds.values())
    assert near(total, MAIN.problem_rate, count)
    assert len(kinds) == len(Problem)
    assert all(near(n, 1 / len(Problem), total) for n in kinds.values()), kinds
    assert near(formats[FileFormat.FACTURX], MAIN.format_facturx, count)
    assert near(formats[FileFormat.UBL], MAIN.format_ubl, count)
    assert near(formats[FileFormat.PDF], MAIN.format_pdf, count)
    assert near(formats[FileFormat.SCAN], MAIN.format_scan, count)


def _overshoot(history: History, measure: str) -> Decimal:
    """How far the worst line is outside its limit, in units of the tolerance."""
    records = history.records
    doc = _docs(history)[0]
    orders = [o for o in records.orders if o.number in history.billed_orders]
    lines = {x.description: x for o in orders for x in o.lines}
    worst: list[Decimal] = []
    for line in doc.lines:
        ordered = lines[line.description.value or ""]
        price = ordered.unit_price or next(
            e.unit_price
            for o in orders
            for e in records.catalogue
            if e.article == ordered.article
            and e.valid_from <= o.ordered_on <= (e.valid_to or o.ordered_on)
            and ordered in o.lines
        )
        accepted = sum(
            (
                x.accepted
                for r in records.receipts
                if r.order_number in history.billed_orders
                for x in r.lines
                if x.article == ordered.article
            ),
            Decimal(0),
        )
        now = line.quantity.value or Decimal(0)
        earlier = sum(
            (
                x.quantity
                for i in records.invoices
                for x in i.lines
                if x.order_number in history.billed_orders and x.article == ordered.article
            ),
            Decimal(0),
        )
        match measure:
            case "price":
                worst.append(((line.unit_price.value or 0) - price) / price / Decimal("0.02"))
            case "alone" | "sum":
                billed = now + (earlier if measure == "sum" else 0)
                if ordered.unit is Unit.PIECE:
                    # No tolerance for pieces: one piece too many is the nearest miss.
                    worst.append(billed - accepted)
                elif accepted:
                    worst.append((billed - accepted) / accepted / Decimal("0.01"))
                elif billed:
                    worst.append(Decimal(100))
            case _:
                raise AssertionError(measure)
    return max(worst)


def _totals_off(history: History) -> Decimal:
    """The largest amount by which one equation is off, in cents."""
    doc = _docs(history)[0]
    zero = Decimal(0)

    def cents(value: Decimal) -> Decimal:
        return value.quantize(Decimal("0.01"), "ROUND_HALF_UP")

    nets = sum((x.net.value or zero for x in doc.lines), zero) + sum(
        ((a.amount.value or zero) * (1 if a.kind == "charge" else -1) for a in doc.adjustments),
        zero,
    )
    net, vat = doc.total_net.value or zero, doc.total_vat.value or zero
    off = [net - nets, (doc.total_gross.value or zero) - net - vat]
    off += [
        (x.net.value or zero) - cents((x.quantity.value or zero) * (x.unit_price.value or zero))
        for x in doc.lines
    ]
    for row in doc.vat_table:
        base, rate = row.base.value or zero, row.rate.value or zero
        rows = sum((x.net.value or zero for x in doc.lines if x.vat_rate.value == rate), zero)
        rows += sum(
            (
                (a.amount.value or zero) * (1 if a.kind == "charge" else -1)
                for a in doc.adjustments
                if a.vat_rate.value == rate
            ),
            zero,
        )
        off += [base - rows, (row.tax.value or zero) - cents(base * rate / 100)]
    off.append(vat - sum((row.tax.value or zero for row in doc.vat_table), zero))
    return max(abs(x) for x in off) * 100


@pytest.mark.parametrize(
    ("problem", "measure"),
    [
        (Problem.PRICE_ABOVE_ORDER, "price"),
        (Problem.QUANTITY_ABOVE_RECEIPT, "alone"),
        (Problem.CUMULATIVE_OVERBILLING, "sum"),
        (Problem.TOTALS_MISMATCH, "totals"),
    ],
)
def test_near_limit_cases_exist(problem: Problem, measure: str) -> None:
    sizes: list[Decimal] = []
    for _, bad in _pairs(problem):
        sizes.append(_totals_off(bad) if measure == "totals" else _overshoot(bad, measure))
    near = sum(size <= 2 for size in sizes)
    far = sum(size > 5 for size in sizes)
    assert near >= SEEDS * 0.05, near
    assert far >= SEEDS * 0.05, far


@pytest.mark.parametrize("problem", [p for p in Problem if p is not Problem.TOTALS_MISMATCH])
def test_corrupted_arithmetic_stays_consistent(problem: Problem) -> None:
    for clean, bad in _pairs(problem):
        for doc in _docs(bad):
            one = bad.model_copy(update={"page": doc, "xml": None})
            # A wrong rate breaks R6 by itself; every equation still has to hold.
            if problem is not Problem.WRONG_VAT_RATE:
                assert "R6" not in oracle(one).broken_rules, (clean.seed, doc)
            else:
                assert _totals_off(one) <= 1, clean.seed


def test_a_changed_account_is_printed() -> None:
    for _, bad in _pairs(Problem.CHANGED_BANK_ACCOUNT):
        assert all(doc.ibans for doc in _docs(bad))


@pytest.mark.parametrize(
    ("problem", "variants"),
    [
        (Problem.CHANGED_BANK_ACCOUNT, {"unknown", "unverified", "expired"}),
        (Problem.ORDER_MISSING_OR_CLOSED, {"closed", "cancelled", "other supplier", "no order"}),
    ],
)
def test_every_variant_occurs(problem: Problem, variants: set[str]) -> None:
    seen: set[str] = set()
    for _, bad in _pairs(problem):
        if problem is Problem.CHANGED_BANK_ACCOUNT:
            iban = _docs(bad)[0].ibans[0].value
            record = [a for a in bad.records.suppliers[0].accounts if a.iban == iban]
            seen.add("unknown" if not record else "expired" if record[0].verified else "unverified")
        elif not bad.billed_orders:
            seen.add("no order")
        else:
            for order in bad.records.orders:
                if order.number in bad.billed_orders:
                    if order.supplier_id != bad.records.suppliers[0].supplier_id:
                        seen.add("other supplier")
                    elif order.status != "open":
                        seen.add(str(order.status))
    assert seen == variants


def test_heldout_kinds_pass_r1_to_r9_or_say_why() -> None:
    for kind in HeldOut:
        other: Counter[str] = Counter()
        for seed in range(SEEDS):
            clean = generate(seed, CLEAN)
            bad = heldout.apply(kind, clean, random.Random(seed))  # noqa: S311
            truth = oracle(bad)
            assert "R10" in truth.broken_rules
            assert truth.problems == (kind,)
            other.update(rule for rule in truth.broken_rules if rule != "R10")
        print(f"{kind}: other rules broken in {SEEDS} cases: {dict(other)}")
        assert not other


def test_shifted_distributions() -> None:
    held = raised = 0
    for seed in range(600):
        assert str(generate(seed, SHIFT_LAYOUTS).layout or "S").startswith("S")
        assert generate(seed, MAIN).layout in (None, *MAIN.layouts)
        history = generate(seed, SHIFT_PRICES)
        if "shift:price_raise" in history.tags:
            raised += 1
            held += "R5" in oracle(history).broken_rules
        other = generate(seed, SHIFT_HELDOUT)
        assert all(isinstance(p, HeldOut) for p in oracle(other).problems)
    assert raised > 150
    assert held > raised * 0.8
