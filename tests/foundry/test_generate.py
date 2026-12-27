import os
import subprocess
import sys
import time
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations
from math import sqrt

from bap.contracts import FileFormat, History, OrderStatus, Unit
from bap.foundry import CLEAN, MAIN, Oddity, generate, oracle

_DUMP = """
from bap.foundry import generate
for seed in range(60):
    print(generate(seed).model_dump_json())
"""


def test_same_seed_same_history() -> None:
    here = [generate(seed).model_dump_json() for seed in range(60)]
    assert here == [generate(seed).model_dump_json() for seed in range(60)]
    other = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _DUMP],
        env={**os.environ, "PYTHONHASHSEED": "12345"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert other.stdout.splitlines() == here


def test_histories_share_no_supplier() -> None:
    suppliers = [generate(seed, CLEAN).records.suppliers[0] for seed in range(2000)]
    for values in (
        [s.supplier_id for s in suppliers],
        [s.company.name for s in suppliers],
        [s.company.vat_id for s in suppliers],
        [s.company.siren for s in suppliers if s.company.siren],
        [a.iban for s in suppliers for a in s.accounts],
    ):
        assert len(set(values)) == len(values)


def test_clean_histories_are_approved() -> None:
    broken: dict[int, tuple[str, ...]] = {}
    for seed in range(2000):
        truth = oracle(generate(seed, CLEAN))
        if not truth.should_approve:
            broken[seed] = truth.broken_rules
    assert not broken


def test_eu_supplier_with_two_measured_unusual_articles_billed() -> None:
    # Seed 16472 once left no measured article for the first line.
    assert oracle(generate(16472, CLEAN)).should_approve


def test_the_world_has_the_announced_shape() -> None:
    long_invoices = 0
    for seed in range(1000):
        history = generate(seed, CLEAN)
        records = history.records
        doc = history.xml or history.page
        assert doc is not None
        assert doc.issue_date.value is not None
        assert 1 <= len(records.orders) <= 4
        long_invoices += len(doc.lines) >= 15
        assert len(doc.lines) <= 25
        assert doc.issue_date.value <= history.received_on
        assert history.received_on.year == 2026
        ordered_on = {o.number: o.ordered_on for o in records.orders}
        for receipt in records.receipts:
            assert ordered_on[receipt.order_number] <= receipt.received_on <= history.received_on
        for receipt in records.receipts:
            if receipt.order_number in history.billed_orders:
                assert receipt.received_on <= doc.issue_date.value
        assert (history.page is None) == (history.file_format is FileFormat.UBL)
        assert (history.xml is None) == (history.file_format in (FileFormat.PDF, FileFormat.SCAN))
        assert history.layout is None or history.layout in MAIN.layouts
        assert not any(tag.startswith("problem:") for tag in history.tags)
    assert long_invoices


def _fits(history: History, orders: tuple[str, ...]) -> bool:
    """R3 and R4 for a set of open orders, written apart from the oracle."""
    records = history.records
    doc = history.xml or history.page
    assert doc is not None
    lines = {x.description: x for o in records.orders if o.number in orders for x in o.lines}
    for line in doc.lines:
        ordered = lines.get(line.description.value or "")
        if ordered is None:
            return False
        accepted = sum(
            (
                x.accepted
                for r in records.receipts
                if r.order_number in orders
                for x in r.lines
                if x.article == ordered.article
            ),
            Decimal(0),
        )
        earlier = sum(
            (
                x.quantity
                for i in records.invoices
                for x in i.lines
                if x.order_number in orders and x.article == ordered.article
            ),
            Decimal(0),
        )
        limit = accepted if ordered.unit is Unit.PIECE else accepted * Decimal("1.01")
        if (line.quantity.value or 0) + earlier > limit:
            return False
    return True


def test_missing_reference_has_exactly_one_fit() -> None:
    checked = several = 0
    for seed in range(4000):
        history = generate(seed, CLEAN)
        if not {"absent:order_number", "absent:mistyped_order_number"} & set(history.tags):
            continue
        open_orders = [o.number for o in history.records.orders if o.status is OrderStatus.OPEN]
        smallest: list[set[str]] = []
        for size in range(1, len(open_orders) + 1):
            for subset in combinations(open_orders, size):
                if not any(fit <= set(subset) for fit in smallest) and _fits(history, subset):
                    smallest.append(set(subset))
        assert smallest == [set(history.billed_orders)], seed
        checked += 1
        several += len(history.billed_orders) > 1
    assert checked > 300
    assert several


def test_mistyped_order_number_is_not_on_the_books() -> None:
    seen = 0
    for seed in range(2000):
        history = generate(seed, CLEAN)
        if "absent:mistyped_order_number" not in history.tags:
            continue
        doc = history.xml or history.page
        assert doc is not None
        known = {o.number for o in history.records.orders}
        assert sum(r.value not in known for r in doc.order_references) == 1
        seen += 1
    assert seen


def _cents(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), ROUND_HALF_UP)


def _shows(history: History, tag: str) -> bool:
    """Whether the facts really carry the oddity that the tag announces."""
    records = history.records
    doc = history.xml or history.page
    assert doc is not None
    orders = {o.number: o for o in records.orders if o.number in history.billed_orders}
    order_lines = {x.article: x for o in orders.values() for x in o.lines}
    billed = {
        line.description.value: (line.quantity.value, line.unit_price.value) for line in doc.lines
    }
    by_article = {
        a: billed[x.description] for a, x in order_lines.items() if x.description in billed
    }
    accepted: Counter[str] = Counter()
    for receipt in records.receipts:
        if receipt.order_number in orders:
            for received in receipt.lines:
                accepted[received.article] += received.accepted
    earlier: Counter[str] = Counter()
    for invoice in records.invoices:
        for line in invoice.lines:
            if line.order_number in orders:
                earlier[line.article] += line.quantity
    prices = [
        (price, order_lines[a].unit_price)
        for a, (_, price) in by_article.items()
        if order_lines[a].unit_price is not None
    ]
    match Oddity(tag):
        case Oddity.PARTIAL_DELIVERY | Oddity.SECOND_DELIVERY:
            return bool(earlier)
        case Oddity.OVER_ORDERED:
            return any(accepted[a] > order_lines[a].quantity for a in by_article)
        case Oddity.OVER_RECEIPT:
            return any(
                order_lines[a].unit is not Unit.PIECE and (q or 0) + earlier[a] > accepted[a]
                for a, (q, _) in by_article.items()
            )
        case Oddity.CALL_OFF:
            return any(x.unit_price is None for x in order_lines.values())
        case Oddity.PRICE_ABOVE:
            call_off = any(x.unit_price is None for x in order_lines.values())
            return call_off or any(p is not None and a is not None and p > a for p, a in prices)
        case Oddity.PRICE_BELOW:
            call_off = any(x.unit_price is None for x in order_lines.values())
            return call_off or any(p is not None and a is not None and p < a for p, a in prices)
        case Oddity.SEVERAL_ORDERS:
            return len(history.billed_orders) > 1
        case Oddity.UNUSUAL_VAT:
            return any(x.vat_rate.value in (0, Decimal("2.1"), 10) for x in doc.lines)
        case Oddity.EXTRA_CHARGE:
            return any(a.kind == "charge" for a in doc.adjustments)
        case Oddity.ALLOWANCE:
            return any(a.kind == "allowance" for a in doc.adjustments)
        case Oddity.TRADING_NAME:
            return doc.supplier.name.value != records.suppliers[0].company.name
        case Oddity.SEVERAL_ACCOUNTS:
            return len(doc.ibans) > 1
        case Oddity.BANK_CHANGE:
            return any(a.valid_to for a in records.suppliers[0].accounts) and bool(doc.ibans)
        case Oddity.ROUNDING_CENT:
            nets = [x.net.value or 0 for x in doc.lines]
            signed = [
                (a.amount.value or 0) * (1 if a.kind == "charge" else -1) for a in doc.adjustments
            ]
            net, vat = doc.total_net.value or 0, doc.total_vat.value or 0
            off = [
                (x.net.value or 0) - _cents((x.quantity.value or 0) * (x.unit_price.value or 0))
                for x in doc.lines
            ]
            off += [
                (row.tax.value or 0) - _cents((row.base.value or 0) * (row.rate.value or 0) / 100)
                for row in doc.vat_table
            ]
            off += [net - sum(nets + signed, Decimal(0)), (doc.total_gross.value or 0) - net - vat]
            return sorted(abs(x) for x in off if x) == [Decimal("0.01")]


def test_tagged_oddities_are_in_the_facts() -> None:
    missing: list[tuple[int, str]] = []
    for seed in range(2000):
        history = generate(seed, CLEAN)
        for tag in history.tags:
            kind, _, name = tag.partition(":")
            if kind == "oddity" and not _shows(history, name):
                missing.append((seed, name))
    assert not missing


def test_observed_rates_match_the_spec() -> None:
    count = 4000
    seen: Counter[str] = Counter()
    for seed in range(count):
        history = generate(seed, CLEAN)
        seen.update(history.tags)
        seen[f"format:{history.file_format}"] += 1
        seen["eu"] += history.records.suppliers[0].company.siren is None

    with_bank = 1 - MAIN.absent_bank_account
    expected = {
        "format:facturx": MAIN.format_facturx,
        "format:ubl": MAIN.format_ubl,
        "format:pdf": MAIN.format_pdf,
        "format:scan": MAIN.format_scan,
        "eu": MAIN.eu_supplier,
        "absent:bank_account": MAIN.absent_bank_account,
        "absent:supplier_ids": MAIN.absent_supplier_ids,
        "absent:order_number": MAIN.absent_order_number,
        "absent:mistyped_order_number": MAIN.mistyped_order_number,
        "absent:article_codes": MAIN.absent_article_codes * (1 - MAIN.format_ubl),
    }
    expected |= {f"oddity:{o}": float(getattr(MAIN, o.value)) for o in Oddity}
    expected["oddity:trading_name"] *= 1 - MAIN.absent_supplier_ids
    expected["oddity:bank_change"] *= with_bank
    expected["oddity:several_accounts"] *= with_bank
    for name, rate in expected.items():
        band = 4 * sqrt(rate * (1 - rate) / count)
        assert abs(seen[name] / count - rate) <= band, (name, seen[name] / count, rate)


def test_a_thousand_histories_take_under_ten_seconds() -> None:
    start = time.perf_counter()
    for seed in range(1000):
        generate(seed)
    assert time.perf_counter() - start < 10
