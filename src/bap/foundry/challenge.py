"""A harder set for the order search: a regular supplier with many open orders.

The invoice does not name its orders properly, and several open orders carry the same
articles. Only the receipts and what is already billed tell which orders it bills.

Uniqueness: an open order has a free quantity per article (accepted, with the tolerance, less
billed), never negative. Adding orders to a set therefore never stops it from fitting. So the
true set is the only one that fits when each of its orders has a "key" article for which all
other open orders together are not enough.
"""

import random
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum

from bap.contracts import (
    BankAccount,
    CatalogueEntry,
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
from bap.foundry import identifiers as ids
from bap.foundry import wordlists
from bap.foundry.amounts import CENT, add_up, num
from bap.foundry.render.content import delivery_date, distractors
from bap.foundry.spec import CLEAN
from bap.foundry.world import (
    BUYER,
    INVOICE_STYLES,
    ORDER_STYLES,
    UNIT_CODES,
    Item,
    Plan,
    draw_plan,
    filed,
    price_list,
    supplier_record,
)

UNFIT_SHARE = 0.15
MEASURED_TOLERANCE = Decimal("1.01")
# Single histories use their seed, up to 9,999,999, and streams start at 30,000,000.
FIRST_SUPPLIER = 20_000_000
ZERO = Decimal(0)


class ChallengeKind(StrEnum):
    NO_NUMBER = "no_number"
    MISTYPED = "mistyped"
    SEVERAL_ORDERS = "several_orders"


class _Unfit(StrEnum):
    CLOSED_ORDER = "closed_order"
    NEVER_ORDERED = "never_ordered"
    EXCESS = "excess"


@dataclass(frozen=True)
class Challenge:
    history: History
    case: ChallengeKind
    true_orders: tuple[str, ...]
    """Empty when no set of open orders fits."""


@dataclass(frozen=True)
class _Article:
    item: Item
    lot: Decimal  # what is usually ordered
    prices: tuple[tuple[date, Decimal], ...]  # from which day, oldest first

    def price_on(self, day: date) -> Decimal:
        return [price for start, price in self.prices if start <= day][-1]


@dataclass
class _Line:
    """An order line and what happened to it."""

    article: _Article
    ordered: Decimal
    received: Decimal = ZERO  # before the delivery of this invoice
    billed: Decimal = ZERO  # by earlier invoices
    now: Decimal = ZERO  # delivered, and billed by this invoice

    @property
    def free(self) -> Decimal:
        accepted = self.received + self.now
        if self.article.item.unit is not Unit.PIECE:
            accepted *= MEASURED_TOLERANCE
        return accepted - self.billed


@dataclass
class _Order:
    ordered_on: date
    lines: list[_Line]
    number: str = ""
    status: OrderStatus = OrderStatus.OPEN


@dataclass(frozen=True)
class _Charge:
    """One line of the invoice."""

    order: _Order | None  # None for goods that were never ordered
    article: _Article
    quantity: Decimal
    price: Decimal


def challenge(seed: int) -> Challenge:
    """The challenge of ``seed``. The same seed gives the same challenge."""
    rng = random.Random(f"challenge:{seed}")  # noqa: S311
    case = rng.choice(tuple(ChallengeKind))
    unfit = rng.choice(tuple(_Unfit)) if rng.random() < UNFIT_SHARE else None
    while True:
        drawn = _draw(rng, seed, case, unfit)
        if drawn:
            return drawn


def typing_errors(number: str) -> tuple[list[str], ...]:
    """Every way to mistype ``number`` once: two digits swapped, a wrong digit, a missing one,
    a doubled one, the letter O for a zero, and 1 for 7 or 7 for 1."""
    digits = [i for i, c in enumerate(number) if c.isdigit()]

    def put(i: int, text: str, length: int = 1) -> str:
        return number[:i] + text + number[i + length :]

    return (
        [
            put(i, number[i + 1] + number[i], 2)
            for i in digits
            if i + 1 in digits and number[i] != number[i + 1]
        ],
        [put(i, d) for i in digits for d in "0123456789" if d != number[i]],
        [put(i, "") for i in digits],
        [put(i, number[i] * 2) for i in digits],
        [put(i, "O") for i in digits if number[i] == "0"],
        [put(i, "7" if number[i] == "1" else "1") for i in digits if number[i] in "17"],
    )


def _key(number: str) -> str:
    return "".join(c for c in number.upper() if c.isalnum())


# --- Articles and quantities ------------------------------------------------------------------


def _articles(rng: random.Random, eu: bool, first_day: date, last_day: date) -> list[_Article]:
    """The regular articles, and last one that is never ordered."""
    usual = [a for a in wordlists.ARTICLES if a[4] in ("5.5", "20")]
    items = price_list(rng, rng.sample(usual, rng.randint(5, 12) + 1), eu)
    span = (last_day - first_day).days
    changes = sorted(
        first_day + timedelta(days=d) for d in rng.sample(range(20, span), rng.randint(1, 2))
    )
    prices = [[(date(2025, 1, 1), item.price)] for item in items]
    for day in changes:
        raised = [i for i in range(len(items)) if rng.random() < 0.7] or [0]
        for i in raised:
            price = prices[i][-1][1]
            factor = Decimal(rng.randint(102, 109)).scaleb(-2)
            prices[i].append((day, max((price * factor).quantize(CENT), price + CENT)))
    articles: list[_Article] = []
    for item, history in zip(items, prices, strict=True):
        lots = (12, 24, 36, 48, 60, 96, 120) if item.unit is Unit.PIECE else (10, 20, 25, 40, 50)
        articles.append(_Article(item, Decimal(rng.choice(lots)), tuple(history)))
    return articles


def _step(unit: Unit) -> Decimal:
    return Decimal(1) if unit is Unit.PIECE else Decimal("0.001")


def _part(rng: random.Random, quantity: Decimal, unit: Unit) -> Decimal:
    """Some of ``quantity``, less than all of it."""
    share = Decimal(rng.randint(2, 8)).scaleb(-1)
    step = _step(unit)
    return max((quantity * share).quantize(step, ROUND_DOWN), step)


def _order(rng: random.Random, articles: Sequence[_Article], ordered_on: date) -> _Order:
    """Most orders carry most of the regular articles."""
    count = rng.randint(max(2, len(articles) - 4), len(articles))
    lines = [_Line(a, a.lot * rng.choice((1, 1, 1, 2))) for a in rng.sample(articles, count)]
    return _Order(ordered_on, lines)


def _deliver(rng: random.Random, line: _Line) -> None:
    """The delivery that this invoice bills, sometimes after an earlier, billed part."""
    unit = line.article.item.unit
    if rng.random() < 0.35:
        line.received = line.billed = _part(rng, line.ordered, unit)
    rest = line.ordered - line.received
    draw = rng.random()
    if draw < 0.2:
        line.now = _part(rng, rest, unit)
    elif draw < 0.45 and unit is not Unit.PIECE:  # weighed goods are rarely exact
        line.now = rest - (rest * Decimal(rng.randint(1, 30)).scaleb(-3)).quantize(_step(unit))
    else:
        line.now = rest


def _past(rng: random.Random, line: _Line) -> None:
    """What became of a line that this invoice does not bill."""
    unit = line.article.item.unit
    draw = rng.random()
    if draw < 0.3:
        return  # not delivered yet
    line.received = line.ordered if rng.random() < 0.6 else _part(rng, line.ordered, unit)
    if draw < 0.7:
        line.billed = line.received
    elif draw < 0.8:
        line.billed = _part(rng, line.received, unit) if line.received > 1 else ZERO


# --- What the invoice bills -------------------------------------------------------------------


def _surplus(open_orders: Sequence[_Order], need: dict[str, Decimal], code: str) -> Decimal:
    free = sum((x.free for o in open_orders for x in o.lines if x.article.item.code == code), ZERO)
    return free - need[code]


def _make_unique(rng: random.Random, open_orders: list[_Order], true: list[_Order]) -> bool:
    """Leave so little of each true order's key article elsewhere that the order is needed."""
    need: defaultdict[str, Decimal] = defaultdict(Decimal)
    limits: dict[str, Decimal] = {}  # the surplus must stay below this
    for order in true:
        delivered = [x for x in order.lines if x.now]
        for line in delivered:
            need[line.article.item.code] += line.now
        pieces = [x for x in delivered if x.article.item.unit is Unit.PIECE]
        key = rng.choice(pieces or delivered)
        code = key.article.item.code
        limits[code] = min(limits.get(code, key.now), key.now)
    for code, limit in limits.items():
        spare = [
            x
            for o in open_orders
            for x in o.lines
            if x.article.item.code == code and not x.now and x.free
        ]
        rng.shuffle(spare)
        while spare and _surplus(open_orders, need, code) >= limit:
            line = spare.pop()
            line.received = line.billed = ZERO
        if _surplus(open_orders, need, code) >= limit:
            return False
    return True


def _raise_quantity(
    rng: random.Random, charges: list[_Charge], open_orders: Sequence[_Order]
) -> None:
    """Bill more of one article than all open orders together have left."""
    need: defaultdict[str, Decimal] = defaultdict(Decimal)
    for charge in charges:
        need[charge.article.item.code] += charge.quantity
    position = rng.randrange(len(charges))
    charge = charges[position]
    unit = charge.article.item.unit
    spare = max(_surplus(open_orders, need, charge.article.item.code), ZERO)
    extra = max(_part(rng, charge.article.lot / 2, unit), _step(unit))
    quantity = charge.quantity + spare.quantize(_step(unit), ROUND_DOWN) + extra
    charges[position] = _Charge(charge.order, charge.article, quantity, charge.price)


def _stated(
    rng: random.Random, case: ChallengeKind, true: Sequence[_Order], taken: set[str]
) -> dict[str, str]:
    """What the invoice says for the number of a true order. Orders left out are not named."""

    def mistyped(number: str) -> str:
        while True:
            errors = rng.choice([kind for kind in typing_errors(number) if kind])
            wrong = rng.choice(errors)
            if _key(wrong) not in taken:
                return wrong

    if case is ChallengeKind.NO_NUMBER:
        return {}
    if case is ChallengeKind.MISTYPED:
        return {true[0].number: mistyped(true[0].number)}
    open_numbers = [o.number for o in true if o.status is OrderStatus.OPEN]
    match rng.choice(("none", "some", "mistyped")):
        case "none":
            return {}
        case "some":
            count = rng.randint(1, min(len(open_numbers), len(true) - 1))
            return {n: n for n in rng.sample(open_numbers, count)}
        case _:
            named = rng.sample([o.number for o in true], rng.randint(1, len(true)))
            wrong = set(rng.sample(named, rng.randint(1, len(named))))
            # A closed order that is named correctly would give the answer away.
            wrong |= set(named) - set(open_numbers)
            return {n: mistyped(n) if n in wrong else n for n in named}


# --- The history ------------------------------------------------------------------------------


def _draw(
    rng: random.Random, seed: int, case: ChallengeKind, unfit: _Unfit | None
) -> Challenge | None:
    """One attempt. None when the books do not single out the true orders."""
    plan = draw_plan(rng.randrange(10**12), CLEAN)
    received_on = date(2026, 6, 1) + timedelta(days=rng.randint(0, 200))
    issued = received_on - timedelta(days=rng.randint(0, 10))
    first_day = max(date(2026, 1, 2), issued - timedelta(days=150))
    last_day = issued - timedelta(days=8)
    *articles, never_ordered = _articles(rng, plan.country != "FR", first_day, last_day)

    def placed() -> _Order:
        day = first_day + timedelta(days=rng.randint(0, (last_day - first_day).days))
        return _order(rng, articles, day)

    several = case is ChallengeKind.SEVERAL_ORDERS
    true = [placed() for _ in range(rng.randint(2, 4) if several else 1)]
    open_count = rng.randint(6, 15)
    if unfit is _Unfit.CLOSED_ORDER:
        open_count += 1  # one of them is closed below
    others = [placed() for _ in range(open_count - len(true))]
    for order in true:
        limit = 3 if several else 8
        delivered = rng.randint(min(2, limit), min(limit, len(order.lines)))
        for i, line in enumerate(rng.sample(order.lines, len(order.lines))):
            (_deliver if i < delivered else _past)(rng, line)
    for order in others:
        for line in order.lines:
            _past(rng, line)
        if all(x.billed == x.ordered for x in order.lines):
            order.lines[0].received = order.lines[0].billed = ZERO  # or it would be closed
    if not _make_unique(rng, true + others, true):
        return None

    closed = [placed() for _ in range(rng.randint(2, 5))]
    for order in closed:
        order.status = OrderStatus.CLOSED
        for line in order.lines:
            line.received = line.billed = line.ordered
    if unfit is _Unfit.CLOSED_ORDER:
        rng.choice(true).status = OrderStatus.CLOSED

    orders = sorted(true + others + closed, key=lambda o: o.ordered_on)
    sequence = rng.randint(100, 8000)
    style = rng.choice(ORDER_STYLES)
    for order in orders:
        sequence += rng.randint(1, 7)  # our own sequence, shared with other suppliers
        order.number = style.format(n=sequence)
    true.sort(key=lambda o: o.ordered_on)

    charges = [
        _Charge(o, x.article, x.now, x.article.price_on(o.ordered_on))
        for o in true
        for x in o.lines
        if x.now
    ]
    if unfit is _Unfit.EXCESS:
        _raise_quantity(rng, charges, true + others)
    if unfit is _Unfit.NEVER_ORDERED:
        price = never_ordered.price_on(issued)
        charges.append(_Charge(None, never_ordered, never_ordered.lot, price))

    stated = _stated(rng, case, true, {_key(o.number) for o in orders})
    supplier, ibans = _supplier(rng, seed, plan, received_on)
    invoices, receipts, number = _books(rng, supplier.supplier_id, orders, issued)
    doc = _document(rng, plan, supplier, number, issued, charges, stated, ibans)
    quantities = _per_article((c.article.item.code, c.quantity) for c in charges)
    if any(
        earlier.total_gross == doc.total_gross.value
        and _per_article((x.article, x.quantity) for x in earlier.lines) == quantities
        for earlier in invoices
    ):
        return None  # it would look like a second invoice for the same goods (R8)

    records = Records(
        buyer=BUYER,
        suppliers=(supplier,),
        catalogue=_catalogue(supplier.supplier_id, [*articles, never_ordered]),
        orders=tuple(
            _purchase_order(rng, supplier.supplier_id, o) for o in rng.sample(orders, len(orders))
        ),
        receipts=receipts,
        invoices=invoices,
    )
    true_orders = () if unfit else tuple(o.number for o in true)
    page = doc
    if plan.no_article_codes:
        no_code = tuple(x.model_copy(update={"article": Field[str]()}) for x in doc.lines)
        page = doc.model_copy(update={"lines": no_code})
    tags = [f"challenge:{case}"] + ([f"unfit:{unfit}"] if unfit else [])
    history = History(
        history_id=f"C-{seed:08d}",
        seed=seed,
        received_on=received_on,
        records=records,
        page=None if plan.file_format is FileFormat.UBL else page,
        xml=doc if plan.file_format in (FileFormat.FACTURX, FileFormat.UBL) else None,
        file_format=plan.file_format,
        layout=plan.layout,
        billed_orders=true_orders,
        tags=tuple(tags),
    )
    delivered = [o.number for o in true if any(x.now for x in o.lines)]
    return Challenge(_with_delivery(rng, history, delivered), case, true_orders)


def _per_article(quantities: Iterable[tuple[str, Decimal]]) -> dict[str, Decimal]:
    total: defaultdict[str, Decimal] = defaultdict(Decimal)
    for code, quantity in quantities:
        total[code] += quantity
    return dict(total)


def _supplier(
    rng: random.Random, seed: int, plan: Plan, received_on: date
) -> tuple[SupplierRecord, tuple[str, ...]]:
    record = supplier_record(rng, FIRST_SUPPLIER + seed, plan.country)
    iban = ids.fictitious_iban(rng, plan.country, f"{seed:07d}", 0)
    since = received_on - timedelta(days=rng.randint(400, 1800))
    account = BankAccount(iban=iban, valid_from=since)
    record = record.model_copy(update={"accounts": (account,)})
    return record, () if plan.no_bank_account else (iban,)


def _books(
    rng: random.Random, supplier_id: str, orders: Sequence[_Order], issued: date
) -> tuple[tuple[RegisteredInvoice, ...], tuple[GoodsReceipt, ...], str]:
    """Earlier invoices and all receipts, and the number of this invoice. The receipts of this
    delivery are dated ``issued`` and moved to the delivery date afterwards."""
    invoices: list[RegisteredInvoice] = []
    receipts: list[GoodsReceipt] = []
    style = rng.choice(INVOICE_STYLES)
    sequence = rng.randint(1, 8000)

    def receipt(order: _Order, day: date, lines: list[tuple[str, Decimal]]) -> None:
        if lines:
            received = tuple(ReceiptLine(article=a, accepted=q) for a, q in lines)
            receipts.append(
                GoodsReceipt(
                    number="",  # given in _with_delivery, when the dates are final
                    order_number=order.number,
                    received_on=day,
                    lines=received,
                )
            )

    for order in orders:
        # An order that is delivered now had its earlier receipts before this delivery.
        latest = issued - timedelta(days=7 if any(x.now for x in order.lines) else 0)
        day = order.ordered_on + timedelta(days=rng.randint(1, (latest - order.ordered_on).days))
        receipt(order, day, [(x.article.item.code, x.received) for x in order.lines if x.received])
        billed = [x for x in order.lines if x.billed]
        if billed:
            sequence += rng.randint(1, 9)
            amounts = [
                (x.billed, x.article.price_on(order.ordered_on), x.article.item.vat_rate)
                for x in billed
            ]
            invoices.append(
                RegisteredInvoice(
                    number=style.format(n=sequence),
                    supplier_id=supplier_id,
                    issue_date=min(issued, day + timedelta(days=rng.randint(0, 3))),
                    total_gross=add_up(amounts).gross,
                    lines=tuple(
                        RegisteredLine(
                            order_number=order.number,
                            article=x.article.item.code,
                            quantity=quantity,
                            unit_price=price,
                        )
                        for x, (quantity, price, _) in zip(billed, amounts, strict=True)
                    ),
                )
            )
    for order in orders:
        receipt(order, issued, [(x.article.item.code, x.now) for x in order.lines if x.now])
    return tuple(invoices), tuple(receipts), style.format(n=sequence + rng.randint(1, 9))


def _with_delivery(rng: random.Random, history: History, delivered: Sequence[str]) -> History:
    """Date this delivery as the document does. Other orders sometimes arrive the same day. In
    half of the cases the warehouse numbers its receipts by delivery note, and one receipt of
    this delivery has the number that the page can show."""
    doc = history.page or history.xml
    assert doc
    assert doc.issue_date.value
    issued = doc.issue_date.value
    day = delivery_date(history, issued)
    receipts: list[GoodsReceipt] = []
    ours: list[int] = []
    for i, receipt in enumerate(history.records.receipts):
        this_delivery = receipt.received_on == issued and receipt.order_number in delivered
        if this_delivery:
            ours.append(i)
        if this_delivery or rng.random() < 0.15:
            receipt = receipt.model_copy(update={"received_on": day})
        receipts.append(receipt)
    if rng.random() < 0.5:
        note = distractors(history).delivery_note
        numbers = [f"BL{n:06d}" for n in rng.sample(range(10**6), len(receipts) + 1)]
        numbers = [n for n in numbers if n != note][: len(receipts)]
        numbers[rng.choice(ours)] = note
        receipts = [
            r.model_copy(update={"number": n}) for r, n in zip(receipts, numbers, strict=True)
        ]
        shown = tuple(rng.sample(receipts, len(receipts)))
    else:
        shown = filed(rng, receipts)
    records = history.records.model_copy(update={"receipts": shown})
    return history.model_copy(update={"records": records})


def _purchase_order(rng: random.Random, supplier_id: str, order: _Order) -> PurchaseOrder:
    return PurchaseOrder(
        number=order.number,
        supplier_id=supplier_id,
        ordered_on=order.ordered_on,
        status=order.status,
        lines=tuple(
            OrderLine(
                article=x.article.item.code,
                description=x.article.item.description,
                unit=x.article.item.unit,
                quantity=x.ordered,
                unit_price=x.article.price_on(order.ordered_on),
            )
            for x in rng.sample(order.lines, len(order.lines))
        ),
    )


def _catalogue(supplier_id: str, articles: Sequence[_Article]) -> tuple[CatalogueEntry, ...]:
    entries: list[CatalogueEntry] = []
    for article in articles:
        item = article.item
        ends = [start - timedelta(days=1) for start, _ in article.prices[1:]]
        for (start, price), end in zip(article.prices, [*ends, None], strict=True):
            entries.append(
                CatalogueEntry(
                    supplier_id=supplier_id,
                    article=item.code,
                    description=item.description,
                    unit=item.unit,
                    unit_price=price,
                    vat_rate=item.vat_rate,
                    valid_from=start,
                    valid_to=end,
                )
            )
    return tuple(entries)


def _text(value: str | None) -> Field[str]:
    return Field[str](value=value)


def _document(
    rng: random.Random,
    plan: Plan,
    supplier: SupplierRecord,
    number: str,
    issued: date,
    charges: Sequence[_Charge],
    stated: dict[str, str],
    ibans: tuple[str, ...],
) -> InvoiceDoc:
    company = supplier.company
    party = PartyFields(name=_text(company.name))
    if not plan.no_supplier_ids:
        siret = ids.siret(company.siren, f"{rng.randint(1, 30):04d}") if company.siren else None
        party = PartyFields(
            name=_text(company.name),
            siren=_text(company.siren),
            siret=_text(siret),
            vat_id=_text(company.vat_id),
        )
    totals = add_up([(c.quantity, c.price, c.article.item.vat_rate) for c in charges])
    on_lines = len(stated) > 1
    return InvoiceDoc(
        number=_text(number),
        issue_date=Field[date](value=issued),
        currency=Field[str](value="EUR"),
        supplier=party,
        buyer=PartyFields(
            name=_text(BUYER.name), siren=_text(BUYER.siren), vat_id=_text(BUYER.vat_id)
        ),
        order_references=tuple(_text(n) for n in stated.values()),
        lines=tuple(
            InvoiceLine(
                article=_text(c.article.item.code),
                description=_text(c.article.item.description),
                quantity=num(c.quantity),
                unit=_text(UNIT_CODES[c.article.item.unit]),
                unit_price=num(c.price),
                vat_rate=num(c.article.item.vat_rate),
                net=num(net),
                order_reference=_text(stated.get(c.order.number) if on_lines and c.order else None),
            )
            for c, net in zip(charges, totals.nets, strict=True)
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
