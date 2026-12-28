"""One independent world per seed: a supplier, its books and the invoice it sends.

``generate`` builds a clean world with the harmless oddities of the plan. Every clean history
satisfies the policy. If the plan has a problem, an operator then changes that world.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    BankAccount,
    CatalogueEntry,
    Company,
    Field,
    FileFormat,
    GoodsReceipt,
    History,
    InvoiceDoc,
    InvoiceLine,
    OrderLine,
    OrderStatus,
    PartyFields,
    PurchaseOrder,
    ReceiptLine,
    Records,
    RegisteredInvoice,
    RegisteredLine,
    SupplierRecord,
    Unit,
    VatRow,
)
from bap.foundry import corrupt, heldout, unseen, wordlists
from bap.foundry import identifiers as ids
from bap.foundry.amounts import CENT, Totals, add_up, cents, num
from bap.foundry.kinds import HeldOut, Oddity, Problem
from bap.foundry.spec import MAIN, PRICE_RAISE, Spec
from bap.foundry.unseen import Unseen

GENERATOR_VERSION = "4"

MILLI = Decimal("0.001")
NORMAL_RATES = (Decimal("5.5"), Decimal(20))
EU_COUNTRIES = ("DE", "BE", "IT", "ES")
LEGAL_FORMS = {
    "FR": ("SAS", "SARL", "SA", "EURL"),
    "DE": ("GmbH", "AG"),
    "BE": ("SRL", "SA", "BV"),
    "IT": ("SRL",),
    "ES": ("SL", "SA"),
}
UNIT_CODES = {Unit.PIECE: "H87", Unit.KILOGRAM: "KGM", Unit.LITRE: "LTR", Unit.METRE: "MTR"}

BUYER_SIREN = ids.siren("04815162")
BUYER = Company(name="Maison Vasseur", siren=BUYER_SIREN, vat_id=ids.french_vat_id(BUYER_SIREN))


@dataclass(frozen=True)
class Plan:
    """What a history is going to be, drawn before anything is built."""

    file_format: FileFormat
    layout: str | None
    country: str
    problem: Problem | HeldOut | Unseen | None
    oddities: frozenset[Oddity]
    no_bank_account: bool
    no_supplier_ids: bool
    no_order_number: bool
    mistyped_order_number: bool
    no_article_codes: bool


@dataclass(frozen=True)
class Item:
    """An article of this supplier, with its catalogue price."""

    code: str
    description: str
    unit: Unit
    price: Decimal
    vat_rate: Decimal


@dataclass
class _Line:
    """One billed article and what stands behind it on the books."""

    item: Item
    order: int
    quantity: Decimal  # billed now
    agreed: Decimal
    price: Decimal  # billed
    accepted_now: Decimal
    call_off: bool = False
    ordered: Decimal = Decimal(0)


@dataclass
class _Books:
    orders: list[PurchaseOrder] = field(default_factory=list[PurchaseOrder])
    receipts: list[GoodsReceipt] = field(default_factory=list[GoodsReceipt])
    invoices: list[RegisteredInvoice] = field(default_factory=list[RegisteredInvoice])

    def receive(self, order: str, day: date, lines: Sequence[tuple[str, Decimal]]) -> None:
        if lines:
            received = tuple(ReceiptLine(article=a, accepted=q) for a, q in lines)
            self.receipts.append(
                GoodsReceipt(number="", order_number=order, received_on=day, lines=received)
            )


def filed(rng: random.Random, receipts: Sequence[GoodsReceipt]) -> tuple[GoodsReceipt, ...]:
    """Number receipts by day of arrival and return them in random order. The order in which they
    were made up would tell which of them belong to the invoice."""
    by_day = sorted(rng.sample(receipts, len(receipts)), key=lambda r: r.received_on)
    numbered = [
        r.model_copy(update={"number": f"GR-{i:04d}"}) for i, r in enumerate(by_day, start=1)
    ]
    return tuple(rng.sample(numbered, len(numbered)))


@dataclass(frozen=True)
class Profile:
    """What stays the same for one supplier over many invoices."""

    supplier: SupplierRecord  # with its accounts
    price_list: tuple[Item, ...]
    order_style: str
    invoice_style: str


@dataclass(frozen=True)
class Position:
    """Where an invoice stands in a supplier's year."""

    received_on: date
    first_order: int  # next sequence numbers of the supplier's styles
    first_invoice: int
    taken_orders: frozenset[str]


def _file_format(
    rng: random.Random, spec: Spec, problem: Problem | HeldOut | Unseen | None
) -> FileFormat:
    """A mismatch needs a hybrid file. The other histories have fewer of those, so that the
    mix over all histories is the one in the spec."""
    if problem is Problem.XML_PAGE_MISMATCH:
        return FileFormat.FACTURX
    hybrid = 0.0
    if Problem.XML_PAGE_MISMATCH in spec.problems:
        hybrid = spec.problem_rate / len(spec.problems)
    weights = {
        FileFormat.FACTURX: max(spec.format_facturx - hybrid, 0.0),
        FileFormat.UBL: spec.format_ubl,
        FileFormat.PDF: spec.format_pdf,
        FileFormat.SCAN: spec.format_scan,
    }
    return rng.choices(list(weights), weights=list(weights.values()))[0]


def draw_plan(seed: int, spec: Spec = MAIN) -> Plan:
    rng = random.Random(f"plan:{seed}")  # noqa: S311
    has_problem = rng.random() < spec.problem_rate
    problem = None
    if has_problem:
        problems = spec.problems
        problem = problems[seed % len(problems)] if spec.in_turn else rng.choice(problems)
    file_format = _file_format(rng, spec, problem)
    layout = None if file_format is FileFormat.UBL else rng.choice(spec.layouts)
    eu = rng.random() < spec.eu_supplier
    country = rng.choice(EU_COUNTRIES) if eu else "FR"

    no_bank = rng.random() < spec.absent_bank_account
    has_xml = file_format in (FileFormat.FACTURX, FileFormat.UBL)
    # EN 16931 asks for the seller's VAT number on a supply between EU countries.
    no_ids = rng.random() < spec.absent_supplier_ids and not (eu and has_xml)
    order_draw = rng.random()
    no_order = order_draw < spec.absent_order_number
    mistyped = not no_order and order_draw < spec.absent_order_number + spec.mistyped_order_number
    no_codes = rng.random() < spec.absent_article_codes and file_format is not FileFormat.UBL

    rates = {
        Oddity.ROUNDING_CENT: spec.rounding_cent,
        Oddity.BANK_CHANGE: spec.bank_change,
        Oddity.PARTIAL_DELIVERY: spec.partial_delivery,
        # EU suppliers are unusual already, so French ones make up the rest of the rate.
        Oddity.UNUSUAL_VAT: 0.0
        if eu
        else (spec.unusual_vat - spec.eu_supplier) / (1 - spec.eu_supplier),
        Oddity.EXTRA_CHARGE: spec.extra_charge,
        Oddity.ALLOWANCE: spec.allowance,
        Oddity.TRADING_NAME: spec.trading_name,
        Oddity.CALL_OFF: spec.call_off,
        Oddity.PRICE_ABOVE: spec.price_above,
        Oddity.PRICE_BELOW: spec.price_below,
        Oddity.SEVERAL_ORDERS: spec.several_orders,
        Oddity.OVER_ORDERED: spec.over_ordered,
        Oddity.OVER_RECEIPT: spec.over_receipt,
        Oddity.SECOND_DELIVERY: spec.second_delivery,
        Oddity.SEVERAL_ACCOUNTS: spec.several_accounts,
    }
    oddities = {oddity for oddity, rate in rates.items() if rng.random() < rate}
    if eu:
        oddities.add(Oddity.UNUSUAL_VAT)
    if no_ids:
        oddities.discard(Oddity.TRADING_NAME)
    if no_bank:
        oddities -= {Oddity.BANK_CHANGE, Oddity.SEVERAL_ACCOUNTS}
    return Plan(
        file_format=file_format,
        layout=layout,
        country=country,
        problem=problem,
        oddities=frozenset(oddities),
        no_bank_account=no_bank,
        no_supplier_ids=no_ids,
        no_order_number=no_order,
        mistyped_order_number=mistyped,
        no_article_codes=no_codes,
    )


def generate(seed: int, spec: Spec = MAIN) -> History:
    """The history of ``seed``. The same seed and spec give the same history."""
    plan = draw_plan(seed, spec)
    history = build(seed, plan)
    rng = random.Random(f"problem:{seed}")  # noqa: S311
    if plan.problem:
        return apply_problem(plan.problem, history, rng)
    if rng.random() < spec.price_raise:
        return _raise_supplier_prices(history, rng)
    if spec.unusual_wording:
        return unseen.reword(history, random.Random(f"wording:{seed}"))  # noqa: S311
    return history


def apply_problem(
    kind: Problem | HeldOut | Unseen, history: History, rng: random.Random
) -> History:
    if isinstance(kind, Problem):
        history = corrupt.apply(kind, history, rng)
    elif isinstance(kind, HeldOut):
        history = heldout.apply(kind, history, rng)
    else:
        history = unseen.apply(kind, history, rng)
    return history.model_copy(update={"tags": tuple(sorted((*history.tags, f"problem:{kind}")))})


def _raise_supplier_prices(history: History, rng: random.Random) -> History:
    """The supplier bills some lines at new prices that nobody agreed to."""
    doc = corrupt.document(history)
    chosen = rng.sample(range(len(doc.lines)), rng.randint(1, max(1, len(doc.lines) // 2)))
    low, high = (int(share * 1000) for share in PRICE_RAISE)
    raised = {i: 1 + Decimal(rng.randint(low, high)) / 1000 for i in chosen}

    def edit(d: InvoiceDoc) -> InvoiceDoc:
        lines = list(d.lines)
        for i, factor in raised.items():
            price = lines[i].unit_price.value
            assert price
            new = (price * factor).quantize(_decimals(price), ROUND_HALF_UP)
            lines[i] = lines[i].model_copy(update={"unit_price": num(new)})
        return d.model_copy(update={"lines": tuple(lines)})

    history = corrupt.change_amounts(history, edit)
    return history.model_copy(update={"tags": (*history.tags, "shift:price_raise")})


# --- Supplier ---------------------------------------------------------------------------------


def _root_name(index: int) -> str:
    parts: list[str] = []
    for choices in (
        wordlists.NAME_STARTS,
        wordlists.NAME_MIDDLES,
        wordlists.NAME_LINKS,
        wordlists.NAME_ENDS,
        wordlists.TRADES,
    ):
        index, position = divmod(index, len(choices))
        parts.append(choices[position])
    start, middle, link, end, trade = parts
    return f"{trade} {start}{middle}{link}{end}"


def supplier_record(rng: random.Random, seed: int, country: str) -> SupplierRecord:
    # Both multipliers are coprime with their modulus, so no two seeds below 320,000 share a
    # name, and no two below 10,000,000 share a company or account number.
    name = f"{_root_name((seed * 104_729 + 7_919) % 320_000)} {rng.choice(LEGAL_FORMS[country])}"
    core = f"{(seed * 7_368_787 + 1_234_567) % 10_000_000:07d}"
    siren = None
    match country:
        case "FR":
            siren = ids.siren("0" + core)
            vat_id = ids.french_vat_id(siren)
        case "DE":
            vat_id = ids.german_vat_id("9" + core)
        case "BE":
            vat_id = ids.belgian_vat_id("0" + core)
        case "IT":
            vat_id = ids.italian_vat_id(core + "999")
        case _:
            vat_id = ids.spanish_vat_id(core)
    return SupplierRecord(
        supplier_id=f"SUP-{seed:08d}",
        company=Company(name=name, siren=siren, vat_id=vat_id),
    )


def _accounts(
    rng: random.Random, seed: int, plan: Plan, received_on: date
) -> tuple[tuple[BankAccount, ...], tuple[str, ...]]:
    """The accounts on record, and the ones the invoice shows."""

    def account(rank: int, start: date, end: date | None = None) -> BankAccount:
        core = f"{(seed * 7_368_787 + 1_234_567) % 10_000_000:07d}"
        iban = ids.fictitious_iban(rng, plan.country, core, rank)
        return BankAccount(iban=iban, valid_from=start, valid_to=end)

    first_day = date(2021, 1, 1) + timedelta(days=rng.randrange(1500))
    if Oddity.BANK_CHANGE in plan.oddities:
        changed_on = received_on - timedelta(days=rng.randrange(61))
        records = [
            account(0, first_day, changed_on - timedelta(days=1)),
            account(1, changed_on),
        ]
    else:
        records = [account(0, first_day)]
    shown = [records[-1].iban]
    if Oddity.SEVERAL_ACCOUNTS in plan.oddities:
        for rank in range(2, 2 + rng.randint(1, 2)):
            records.append(account(rank, first_day))
            shown.append(records[-1].iban)
    return tuple(records), () if plan.no_bank_account else tuple(shown)


# --- Articles and billed lines ----------------------------------------------------------------


def _unit_price(rng: random.Random, low: str, high: str) -> Decimal:
    places = rng.choices((2, 3, 4), weights=(90, 6, 4))[0]
    scale = 10**places
    return Decimal(rng.randint(int(Decimal(low) * scale), int(Decimal(high) * scale))).scaleb(
        -places
    )


def _codes(rng: random.Random, count: int) -> list[str]:
    prefix = "".join(rng.choices("ABCDEFGHKLMNPRSTVX", k=2))
    styles = (
        "{n:06d}",
        "A-{n:05d}",
        "{p}{n:05d}",
        "{p}-{n:05d}",
        "REF{n}",
        "{t}.{u:03d}",
        "{n}-{p}",
        "{p}/{t:02d}/{u:03d}",
    )
    style = rng.choice(styles)
    numbers = rng.sample(range(1000, 99999), count)
    return [style.format(n=n, p=prefix, t=n // 1000, u=n % 1000) for n in numbers]


def price_list(
    rng: random.Random, articles: Sequence[tuple[str, str, str, str, str]], eu: bool
) -> list[Item]:
    """A supplier's codes and prices for these articles. EU suppliers bill without VAT."""
    return [
        Item(
            code=code,
            description=description,
            unit=Unit(unit),
            price=_unit_price(rng, low, high),
            vat_rate=Decimal(0) if eu else Decimal(rate),
        )
        for code, (unit, description, low, high, rate) in zip(
            _codes(rng, len(articles)), articles, strict=True
        )
    ]


def _items(
    rng: random.Random, plan: Plan, lines: int, pool: Sequence[Item]
) -> tuple[list[Item], list[Item]]:
    """The articles billed, and others for the orders that are not."""
    usual = (Decimal(0), *NORMAL_RATES)
    normal = [a for a in pool if a.vat_rate in usual]
    unusual = [a for a in pool if a.vat_rate not in usual]
    billed = rng.sample(normal, lines)
    if unusual and Oddity.UNUSUAL_VAT in plan.oddities:
        for position, item in enumerate(rng.sample(unusual, min(lines, rng.randint(1, 2)))):
            billed[position] = item
    if Oddity.OVER_RECEIPT in plan.oddities and billed[0].unit is Unit.PIECE:
        # The tolerance exists for measured goods only, so the first line must be one.
        choices = unusual if billed[0] in unusual else normal
        billed[0] = rng.choice([a for a in choices if a.unit is not Unit.PIECE and a not in billed])
    free = [a for a in normal if a not in billed]
    return billed, rng.sample(free, min(len(free), rng.randint(8, 20)))


def _quantity(rng: random.Random, unit: Unit) -> Decimal:
    if unit is Unit.PIECE:
        return Decimal(rng.randint(1, rng.choice((6, 24, 60, 200))))
    places = rng.randrange(4)
    return Decimal(rng.randint(10**places, 60 * 10**places)).scaleb(-places)


def _decimals(value: Decimal) -> Decimal:
    exponent = value.as_tuple().exponent
    assert isinstance(exponent, int)
    return Decimal(1).scaleb(exponent)


def _billed_lines(
    rng: random.Random, plan: Plan, pool: Sequence[Item]
) -> tuple[list[_Line], list[Item]]:
    odd = plan.oddities
    count = rng.randint(15, 25) if rng.random() < 0.05 else rng.randint(1, 12)
    if Oddity.SEVERAL_ORDERS in odd or {Oddity.PRICE_ABOVE, Oddity.PRICE_BELOW} <= odd:
        count = max(count, 2)
    orders = rng.randint(2, min(3, count)) if Oddity.SEVERAL_ORDERS in odd else 1
    of_order = sorted([*range(orders), *(rng.randrange(orders) for _ in range(count - orders))])
    items, others = _items(rng, plan, count, pool)

    lines: list[_Line] = []
    for item, order in zip(items, of_order, strict=True):
        quantity = _quantity(rng, item.unit)
        if Oddity.OVER_ORDERED in odd and not lines:
            quantity = max(quantity, Decimal(2))  # so that less than this can be ordered
        agreed = item.price
        if rng.random() < 0.4:  # a price negotiated below the catalogue
            share = Decimal(rng.randint(920, 1000)).scaleb(-3)
            agreed = max((item.price * share).quantize(_decimals(item.price)), Decimal("0.50"))
        lines.append(
            _Line(item, order, quantity, agreed=agreed, price=agreed, accepted_now=quantity)
        )

    if Oddity.CALL_OFF in odd:
        for line in rng.sample(lines, rng.randint(1, count)):
            line.call_off = True
            line.agreed = line.price = line.item.price
    positions = rng.sample(range(count), count)
    if Oddity.PRICE_ABOVE in odd:
        _raise_prices(rng, [lines[i] for i in positions[: rng.randint(1, max(1, count // 2))]])
    if Oddity.PRICE_BELOW in odd:
        line = lines[positions[-1]]
        step = _decimals(line.agreed)
        discount = (line.agreed * Decimal(rng.randint(1, 100)).scaleb(-3)).quantize(step)
        line.price = line.agreed - max(discount, step)
    if Oddity.OVER_RECEIPT in odd:
        line = lines[0]
        share = Decimal(rng.randint(3, 9)).scaleb(-3)
        excess = max((line.quantity * share).quantize(MILLI, ROUND_DOWN), MILLI)
        line.accepted_now = line.quantity - excess
    return lines, others


def _raise_prices(rng: random.Random, lines: list[_Line]) -> None:
    """Bill above the agreed price, within 2% on each line and 50.00 EUR in all."""
    budget = Decimal("50.00")
    for line in lines:
        step = _decimals(line.agreed)
        limit = min(line.agreed * Decimal("0.02"), budget / line.quantity)
        steps = int((limit / step).to_integral_value(ROUND_DOWN))
        if steps >= 1:
            # Now and then exactly at the limit.
            raise_by = step * (steps if rng.random() < 0.1 else rng.randint(1, steps))
            line.price = line.agreed + raise_by
            budget -= raise_by * line.quantity


def _earlier_deliveries(
    rng: random.Random, plan: Plan, lines: list[_Line]
) -> list[dict[int, Decimal]]:
    """What earlier invoices billed: for each, the quantity by position of the line."""
    deliveries: list[dict[int, Decimal]] = []
    if Oddity.PARTIAL_DELIVERY in plan.oddities:
        first_order = [i for i, line in enumerate(lines) if line.order == 0]
        for _ in range(rng.choices((1, 2), weights=(3, 1))[0]):
            part = rng.sample(first_order, rng.randint(1, len(first_order)))
            deliveries.append({i: _quantity(rng, lines[i].item.unit) for i in sorted(part)})
    if Oddity.SECOND_DELIVERY in plan.oddities:
        deliveries.append({i: line.quantity for i, line in enumerate(lines)})
    return deliveries


def _set_ordered_quantities(
    rng: random.Random, plan: Plan, lines: list[_Line], earlier: list[dict[int, Decimal]]
) -> None:
    for i, line in enumerate(lines):
        line.ordered = line.accepted_now + sum((d.get(i, Decimal(0)) for d in earlier), Decimal(0))
        if Oddity.PARTIAL_DELIVERY in plan.oddities and rng.random() < 0.3:
            line.ordered += _quantity(rng, line.item.unit)  # still to be delivered
    if Oddity.OVER_ORDERED in plan.oddities:
        line = lines[0]
        accepted = line.accepted_now + sum((d.get(0, Decimal(0)) for d in earlier), Decimal(0))
        step = Decimal(1) if line.item.unit is Unit.PIECE else MILLI
        line.ordered = accepted - max((accepted * Decimal("0.05")).quantize(step, ROUND_DOWN), step)


# --- Charges and allowances -------------------------------------------------------------------


def _adjustments(
    rng: random.Random, plan: Plan, lines: list[_Line]
) -> list[tuple[AdjustmentKind, str, Decimal, Decimal]]:
    rates = sorted({line.item.vat_rate for line in lines})
    result: list[tuple[AdjustmentKind, str, Decimal, Decimal]] = []
    if Oddity.EXTRA_CHARGE in plan.oddities:
        total = Decimal(2500 if rng.random() < 0.1 else rng.randint(450, 2500)).scaleb(-2)
        labels = rng.sample(("Frais de port", "Emballage"), rng.choices((1, 2), (4, 1))[0])
        first = total if len(labels) == 1 else cents(total * Decimal("0.6"))
        for label, amount in zip(labels, (first, total - first), strict=False):
            result.append((AdjustmentKind.CHARGE, label, amount, rng.choice(rates)))
    if Oddity.ALLOWANCE in plan.oddities:
        rate = rng.choice(rates)
        net = sum(
            (cents(x.quantity * x.price) for x in lines if x.item.vat_rate == rate), Decimal(0)
        )
        amount = max(cents(net * Decimal(rng.randint(10, 50)).scaleb(-3)), CENT)
        result.append((AdjustmentKind.ALLOWANCE, "Remise commerciale", amount, rate))
    return result


# --- Numbers and dates ------------------------------------------------------------------------


ORDER_STYLES = (
    "PO-2026-{n:05d}",
    "BC26-{n:04d}",
    "CMD/2026/{n:04d}",
    "MV-{n:06d}",
    "45{n:08d}",
    "BC-2026-{n:04d}",
    "ACH26-{n:05d}",
    "2026/BC/{n:04d}",
)
INVOICE_STYLES = (
    "FA-2026-{n:04d}",
    "F2026/{n:04d}",
    "2026-{n:06d}",
    "INV-{n:06d}",
    "FAC 26 {n:04d}",
    "26FA{n:05d}",
    "VF26.{n:05d}",
    "{n:08d}",
)


def _order_numbers(rng: random.Random, style: str, count: int, first: int | None) -> list[str]:
    sequence = rng.sample(range(100, 9999), count) if first is None else range(first, first + count)
    return [style.format(n=n) for n in sequence]


def _invoice_numbers(rng: random.Random, style: str, count: int, first: int | None) -> list[str]:
    """In increasing order."""
    sequence = rng.sample(range(1, 9999), count) if first is None else range(first, first + count)
    return [style.format(n=n) for n in sorted(sequence)]


def _mistype(rng: random.Random, number: str, taken: set[str]) -> str:
    """Change one or two digits until the number is not on the books."""

    def key(text: str) -> str:
        return "".join(c for c in text.upper() if c.isalnum())

    digits = [i for i, c in enumerate(number) if c.isdigit()]
    known = {key(n) for n in taken}
    while True:
        chars = list(number)
        for i in rng.sample(digits, rng.randint(1, 2)):
            chars[i] = rng.choice("0123456789".replace(chars[i], ""))
        result = "".join(chars)
        if key(result) not in known:
            return result


def _days(rng: random.Random, low: int, high: int) -> timedelta:
    return timedelta(days=rng.randint(low, high))


# --- Orders -----------------------------------------------------------------------------------


def _order_line(item: Item, quantity: Decimal, price: Decimal | None) -> OrderLine:
    return OrderLine(
        article=item.code,
        description=item.description,
        unit=item.unit,
        quantity=quantity,
        unit_price=price,
    )


def _other_orders(
    rng: random.Random,
    books: _Books,
    supplier_id: str,
    numbers: list[str],
    invoice_numbers: list[str],
    lines: list[_Line],
    others: list[Item],
    received_on: date,
) -> None:
    """Orders that this invoice does not bill.

    An open one may repeat a billed article only if it received less of it than is billed, and
    no article is repeated twice. Billed orders share no article, so the billed set is the only
    smallest set of open orders that fits the invoice.
    """
    repeatable = list(lines)
    rng.shuffle(repeatable)
    for number in numbers:
        status = rng.choices(
            (OrderStatus.OPEN, OrderStatus.CLOSED, OrderStatus.CANCELLED), weights=(6, 3, 1)
        )[0]
        floor = min(date(2026, 1, 2), received_on - timedelta(days=20))
        ordered_on = max(floor, received_on - _days(rng, 5, 150))
        delivered_on = min(received_on, ordered_on + _days(rng, 1, 20))
        own = rng.sample(others, rng.randint(1, min(8, len(others))))
        order_lines = [_order_line(i, _quantity(rng, i.unit), i.price) for i in own]
        received: list[tuple[str, Decimal]] = []
        for _ in range(rng.randint(0, 3)):
            if not repeatable:
                break
            line = repeatable.pop()
            order_lines.append(_order_line(line.item, line.quantity, line.item.price))
            step = Decimal(1) if line.item.unit is Unit.PIECE else MILLI
            share = Decimal(rng.randint(0, 6)).scaleb(-1)
            accepted = (line.quantity * share).quantize(step, ROUND_DOWN)
            if accepted and status is not OrderStatus.CANCELLED:
                received.append((line.item.code, accepted))

        billed_before = status is not OrderStatus.CANCELLED and rng.random() < 0.3
        if billed_before or (status is OrderStatus.CLOSED and rng.random() < 0.5):
            received += [(x.article, x.quantity) for x in order_lines[: len(own)]]
        if billed_before:
            registered = tuple(
                RegisteredLine(
                    order_number=number, article=i.code, quantity=x.quantity, unit_price=i.price
                )
                for i, x in zip(own, order_lines, strict=False)
            )
            total = add_up(
                [(x.quantity, i.price, i.vat_rate) for i, x in zip(own, order_lines, strict=False)]
            )
            books.invoices.append(
                RegisteredInvoice(
                    number=invoice_numbers.pop(),
                    supplier_id=supplier_id,
                    issue_date=min(received_on, delivered_on + _days(rng, 0, 10)),
                    total_gross=total.gross,
                    lines=registered,
                )
            )
        rng.shuffle(order_lines)
        books.orders.append(
            PurchaseOrder(
                number=number,
                supplier_id=supplier_id,
                ordered_on=ordered_on,
                status=status,
                lines=tuple(order_lines),
            )
        )
        books.receive(number, delivered_on, received)


def _catalogue(
    rng: random.Random,
    supplier_id: str,
    items: list[Item],
    revised: dict[str, date],
) -> tuple[CatalogueEntry, ...]:
    """``revised`` gives the day on which the price of an article went up."""
    entries: list[CatalogueEntry] = []
    for item in items:
        current = CatalogueEntry(
            supplier_id=supplier_id,
            article=item.code,
            description=item.description,
            unit=item.unit,
            unit_price=item.price,
            vat_rate=item.vat_rate,
            valid_from=date(2025, 1, 1),
        )
        day = revised.get(item.code)
        if day is None:
            entries.append(current)
            continue
        raised = item.price * Decimal(rng.randint(103, 110)).scaleb(-2)
        entries.append(current.model_copy(update={"valid_to": day - timedelta(days=1)}))
        entries.append(
            current.model_copy(
                update={"unit_price": raised.quantize(_decimals(item.price)), "valid_from": day}
            )
        )
    return tuple(entries)


# --- The history ------------------------------------------------------------------------------


def _text(value: str | None) -> Field[str]:
    return Field[str](value=value)


def _document(
    rng: random.Random,
    plan: Plan,
    company: Company,
    *,
    number: str,
    issue_date: date,
    order_numbers: list[str],  # all on the books, the billed ones first
    taken_orders: frozenset[str],
    lines: list[_Line],
    adjustments: list[tuple[AdjustmentKind, str, Decimal, Decimal]],
    totals: Totals,
    ibans: tuple[str, ...],
) -> InvoiceDoc:
    """What the invoice states."""
    name = company.name
    if Oddity.TRADING_NAME in plan.oddities:
        root = name.split()[1]
        name = f"{rng.choice(wordlists.TRADING_PREFIXES)} {root}"
    party = PartyFields(name=_text(name))
    if not plan.no_supplier_ids:
        siret = ids.siret(company.siren, f"{rng.randint(1, 30):04d}") if company.siren else None
        party = PartyFields(
            name=_text(name),
            siren=_text(company.siren),
            siret=_text(siret),
            vat_id=_text(company.vat_id),
        )
    stated: list[str] = [] if plan.no_order_number else list(order_numbers[: lines[-1].order + 1])
    if plan.mistyped_order_number:
        wrong = rng.randrange(len(stated))
        stated[wrong] = _mistype(rng, stated[wrong], set(order_numbers) | taken_orders)
    on_lines = len(stated) > 1

    return InvoiceDoc(
        number=_text(number),
        issue_date=Field[date](value=issue_date),
        currency=Field[str](value="EUR"),
        supplier=party,
        buyer=PartyFields(
            name=_text(BUYER.name), siren=_text(BUYER.siren), vat_id=_text(BUYER.vat_id)
        ),
        order_references=tuple(_text(n) for n in stated),
        lines=tuple(
            InvoiceLine(
                article=_text(x.item.code),
                description=_text(x.item.description),
                quantity=num(x.quantity),
                unit=_text(UNIT_CODES[x.item.unit]),
                unit_price=num(x.price),
                vat_rate=num(x.item.vat_rate),
                net=num(net),
                order_reference=_text(stated[x.order] if on_lines else None),
            )
            for x, net in zip(lines, totals.nets, strict=True)
        ),
        adjustments=tuple(
            Adjustment(kind=kind, label=_text(label), amount=num(amount), vat_rate=num(rate))
            for kind, label, amount, rate in adjustments
        ),
        vat_table=tuple(
            VatRow(rate=num(rate), base=num(base), tax=num(tax))
            for rate, base, tax in totals.vat_table
        ),
        total_net=num(totals.net),
        total_vat=num(totals.vat),
        total_gross=num(totals.gross),
        ibans=tuple(_text(iban) for iban in ibans),
    )


def build(
    seed: int, plan: Plan, profile: Profile | None = None, place: Position | None = None
) -> History:
    """A clean history. A profile and a position place it in one supplier's year."""
    rng = random.Random(f"world:{seed}")  # noqa: S311
    if profile:
        supplier = profile.supplier
        pool: Sequence[Item] = profile.price_list
        order_style, invoice_style = profile.order_style, profile.invoice_style
    else:
        supplier = supplier_record(rng, seed, plan.country)
        pool = price_list(rng, wordlists.ARTICLES, plan.country != "FR")
        order_style, invoice_style = rng.choice(ORDER_STYLES), rng.choice(INVOICE_STYLES)
    lines, others = _billed_lines(rng, plan, pool)
    earlier = _earlier_deliveries(rng, plan, lines)
    _set_ordered_quantities(rng, plan, lines, earlier)

    # Numbers. The billed orders come first.
    billed_count = lines[-1].order + 1
    order_count = max(billed_count, rng.randint(1, 4))
    first_order = place.first_order if place else None
    order_numbers = _order_numbers(rng, order_style, order_count, first_order)
    billed = tuple(order_numbers[:billed_count])
    spare = _invoice_numbers(
        rng,
        invoice_style,
        len(earlier) + 1 + order_count - billed_count,
        place.first_invoice if place else None,
    )
    number = spare.pop()
    earlier_numbers = spare[: len(earlier)]
    other_numbers = spare[len(earlier) :]

    # Dates: order, one receipt per delivery, issue, reception of the invoice.
    spread = [_days(rng, 0, 5) for _ in billed]
    gaps = [_days(rng, 1, 8) for _ in range(len(earlier) + 1)]
    to_issue, to_reception = _days(rng, 0, 10), _days(rng, 0, 15)
    if place:
        start = place.received_on - max(spread) - sum(gaps, timedelta()) - to_issue
        start -= to_reception
    else:
        start = date(2026, 1, 1) + _days(rng, 4, 270)
    ordered_on = [start + extra for extra in spread]
    delivered_on: list[date] = []
    day = max(ordered_on)
    for gap in gaps:
        day += gap
        delivered_on.append(day)
    issue_date = day + to_issue
    received_on = issue_date + to_reception

    books = _Books()
    for order, (order_number, order_day) in enumerate(zip(billed, ordered_on, strict=True)):
        books.orders.append(
            PurchaseOrder(
                number=order_number,
                supplier_id=supplier.supplier_id,
                ordered_on=order_day,
                lines=tuple(
                    _order_line(x.item, x.ordered, None if x.call_off else x.agreed)
                    for x in lines
                    if x.order == order
                ),
            )
        )
    for delivery, receipt_day in zip(earlier, delivered_on, strict=False):
        for order, order_number in enumerate(billed):
            books.receive(
                order_number,
                receipt_day,
                [(lines[i].item.code, q) for i, q in delivery.items() if lines[i].order == order],
            )
    for order, order_number in enumerate(billed):
        books.receive(
            order_number,
            delivered_on[-1],
            [(x.item.code, x.accepted_now) for x in lines if x.order == order],
        )

    # This invoice.
    adjustments = _adjustments(rng, plan, lines)
    amounts = [(x.quantity, x.price, x.item.vat_rate) for x in lines]
    charged = [(kind, amount, rate) for kind, _, amount, rate in adjustments]
    totals = add_up(amounts, charged)
    if Oddity.ROUNDING_CENT in plan.oddities:
        taxed = [("tax", i) for i, (rate, _, _) in enumerate(totals.vat_table) if rate]
        equations = [("line", rng.randrange(len(lines)))]
        if plan.file_format in (FileFormat.PDF, FileFormat.SCAN):
            # EN 16931 has no tolerance for the totals, so XML files keep them exact.
            equations += [("total_net", 0), ("total_gross", 0)]
        if taxed:
            equations.append(rng.choice(taxed))
        equation, position = rng.choice(equations)
        totals = add_up(amounts, charged, (equation, position, rng.choice((CENT, -CENT))))

    # Earlier invoices for the billed orders.
    for position, (delivery, earlier_number) in enumerate(
        zip(earlier, earlier_numbers, strict=True)
    ):
        parts = [(lines[i], q) for i, q in delivery.items()]
        identical = Oddity.SECOND_DELIVERY in plan.oddities and position == len(earlier) - 1
        gross = (
            totals.gross
            if identical
            else add_up([(q, x.price, x.item.vat_rate) for x, q in parts]).gross
        )
        books.invoices.append(
            RegisteredInvoice(
                number=earlier_number,
                supplier_id=supplier.supplier_id,
                issue_date=min(issue_date, delivered_on[position] + _days(rng, 0, 3)),
                total_gross=gross,
                lines=tuple(
                    RegisteredLine(
                        order_number=billed[x.order],
                        article=x.item.code,
                        quantity=q,
                        unit_price=x.price,
                    )
                    for x, q in parts
                ),
            )
        )

    _other_orders(
        rng,
        books,
        supplier.supplier_id,
        order_numbers[billed_count:],
        other_numbers,
        lines,
        others,
        received_on,
    )

    if profile:
        # A supplier in a stream keeps its prices and its accounts.
        revised: dict[str, date] = {}
        items = list(pool)
        shown_ibans = () if plan.no_bank_account else tuple(a.iban for a in supplier.accounts)
    else:
        revised = {
            x.item.code: order_day + _days(rng, 1, (issue_date - order_day).days)
            for x in lines
            for order_day in (ordered_on[x.order],)
            if x.call_off and rng.random() < 0.5
        }
        items = [x.item for x in lines] + others
        accounts, shown_ibans = _accounts(rng, seed, plan, received_on)
        supplier = supplier.model_copy(update={"accounts": accounts})
    records = Records(
        buyer=BUYER,
        suppliers=(supplier,),
        catalogue=_catalogue(rng, supplier.supplier_id, items, revised),
        orders=tuple(rng.sample(books.orders, len(books.orders))),
        receipts=filed(random.Random(f"receipts:{seed}"), books.receipts),  # noqa: S311
        invoices=tuple(books.invoices),
    )

    doc = _document(
        rng,
        plan,
        supplier.company,
        number=number,
        issue_date=issue_date,
        order_numbers=order_numbers,
        taken_orders=place.taken_orders if place else frozenset(),
        lines=lines,
        adjustments=adjustments,
        totals=totals,
        ibans=shown_ibans,
    )
    page = doc
    if plan.no_article_codes:
        no_code = tuple(x.model_copy(update={"article": Field[str]()}) for x in doc.lines)
        page = doc.model_copy(update={"lines": no_code})

    absent = {
        "bank_account": plan.no_bank_account,
        "supplier_ids": plan.no_supplier_ids,
        "order_number": plan.no_order_number,
        "mistyped_order_number": plan.mistyped_order_number,
        "article_codes": plan.no_article_codes,
    }
    tags = [f"oddity:{oddity}" for oddity in plan.oddities]
    tags += [f"absent:{what}" for what, applies in absent.items() if applies]
    return History(
        history_id=f"H-{seed:08d}",
        seed=seed,
        received_on=received_on,
        records=records,
        page=None if plan.file_format is FileFormat.UBL else page,
        xml=doc if plan.file_format in (FileFormat.FACTURX, FileFormat.UBL) else None,
        file_format=plan.file_format,
        layout=plan.layout,
        billed_orders=billed,
        tags=tuple(sorted(tags)),
    )
