"""One operator per kind of problem.

Each turns a clean history into one that the policy holds for that reason alone. Where the
change would break a second rule, the operator adjusts the facts so that it does not.
"""

import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    BankAccount,
    Field,
    FileFormat,
    GoodsReceipt,
    History,
    InvoiceDoc,
    OrderLine,
    OrderStatus,
    PartyFields,
    PurchaseOrder,
    ReceiptLine,
    RegisteredInvoice,
    RegisteredLine,
    Unit,
)
from bap.foundry import identifiers as ids
from bap.foundry import wordlists
from bap.foundry.amounts import CENT, add_up, cents, num, of, recompute
from bap.foundry.kinds import Problem
from bap.foundry.spec import (
    CHARGE_EXCESS,
    MAIN,
    NEAR_LIMIT_SHARE,
    PIECE_EXCESS,
    PRICE_EXCESS,
    QUANTITY_EXCESS,
    TOTALS_OFF,
    Sizes,
)

MILLI = Decimal("0.001")
FRENCH_RATES = (Decimal(20), Decimal(10), Decimal("5.5"), Decimal("2.1"))
TOLERANCE = Decimal("0.01")  # measured goods
LAST_DAY = date(2026, 12, 31)


# --- Reading a clean history ------------------------------------------------------------------


@dataclass(frozen=True)
class Billed:
    """One line of a clean invoice and what stands behind it on the books."""

    index: int
    order: PurchaseOrder
    ordered: OrderLine
    quantity: Decimal
    price: Decimal
    agreed: Decimal
    accepted: Decimal
    earlier: Decimal
    spare: Decimal
    """Accepted on other open orders, which the order search could add to the billed ones."""

    @property
    def measured(self) -> bool:
        return self.ordered.unit is not Unit.PIECE

    @property
    def tolerated(self) -> Decimal:
        return 1 + TOLERANCE if self.measured else Decimal(1)


def document(history: History) -> InvoiceDoc:
    """The XML if there is one, otherwise the page."""
    doc = history.xml or history.page
    if doc is None:
        raise ValueError("a history has a page, XML or both")
    return doc


def _accepted(history: History, orders: set[str], article: str) -> Decimal:
    return sum(
        (
            line.accepted
            for receipt in history.records.receipts
            if receipt.order_number in orders
            for line in receipt.lines
            if line.article == article
        ),
        Decimal(0),
    )


def billed(history: History) -> list[Billed]:
    doc = document(history)
    records = history.records
    orders = [o for o in records.orders if o.number in history.billed_orders]
    by_description = {line.description: (o, line) for o in orders for line in o.lines}
    stated = {r.value for r in doc.order_references}
    searched = not stated or not stated <= {o.number for o in records.orders}
    others = {
        o.number
        for o in records.orders
        if searched and o.status is OrderStatus.OPEN and o.number not in history.billed_orders
    }
    result: list[Billed] = []
    for index, line in enumerate(doc.lines):
        order, ordered = by_description[line.description.value or ""]
        agreed = ordered.unit_price
        if agreed is None:
            agreed = next(
                e.unit_price
                for e in records.catalogue
                if e.article == ordered.article
                and e.valid_from <= order.ordered_on <= (e.valid_to or order.ordered_on)
            )
        earlier = sum(
            (
                x.quantity
                for invoice in records.invoices
                for x in invoice.lines
                if x.order_number in history.billed_orders and x.article == ordered.article
            ),
            Decimal(0),
        )
        result.append(
            Billed(
                index=index,
                order=order,
                ordered=ordered,
                quantity=of(line.quantity),
                price=of(line.unit_price),
                agreed=agreed,
                accepted=_accepted(history, set(history.billed_orders), ordered.article),
                earlier=earlier,
                spare=_accepted(history, others, ordered.article),
            )
        )
    return result


def registered(history: History) -> RegisteredInvoice:
    """This invoice as the ERP would hold it after posting."""
    doc = document(history)
    if doc.number.value is None or doc.issue_date.value is None:
        raise ValueError("a clean invoice has a number and a date")
    return RegisteredInvoice(
        number=doc.number.value,
        supplier_id=history.records.suppliers[0].supplier_id,
        issue_date=doc.issue_date.value,
        total_gross=of(doc.total_gross),
        lines=tuple(
            RegisteredLine(
                order_number=b.order.number,
                article=b.ordered.article,
                quantity=b.quantity,
                unit_price=b.price,
            )
            for b in billed(history)
        ),
    )


# --- Changing it ------------------------------------------------------------------------------


def change(history: History, edit: Callable[[InvoiceDoc], InvoiceDoc]) -> History:
    """The same edit on the page and in the XML."""
    update = {
        "page": None if history.page is None else edit(history.page),
        "xml": None if history.xml is None else edit(history.xml),
    }
    return history.model_copy(update=update)


def change_amounts(history: History, edit: Callable[[InvoiceDoc], InvoiceDoc]) -> History:
    """An edit after which every dependent amount is computed again."""
    result = change(history, lambda doc: recompute(edit(doc)))
    # Computing again removes a harmless rounding difference.
    tags = tuple(t for t in result.tags if t != "oddity:rounding_cent")
    return result.model_copy(update={"tags": tags})


def _with_records(history: History, **update: object) -> History:
    return history.model_copy(update={"records": history.records.model_copy(update=update)})


def _with_line(doc: InvoiceDoc, index: int, **update: object) -> InvoiceDoc:
    lines = list(doc.lines)
    lines[index] = lines[index].model_copy(update=update)
    return doc.model_copy(update={"lines": tuple(lines)})


def _text(value: str) -> Field[str]:
    return Field[str](value=value)


def _size(rng: random.Random, sizes: Sizes, step: Decimal) -> Decimal:
    low, high = sizes.near if rng.random() < NEAR_LIMIT_SHARE else sizes.far
    return rng.randint(int(low / step), int(high / step)) * step


def _exponent(value: Decimal) -> Decimal:
    exponent = value.as_tuple().exponent
    assert isinstance(exponent, int)
    return Decimal(1).scaleb(exponent)


def _digits(rng: random.Random, length: int) -> str:
    return f"{rng.randrange(10**length):0{length}d}"


def new_number(rng: random.Random, history: History) -> str:
    """A number in the supplier's style that is not on the books."""
    old = document(history).number.value or ""
    tail = re.search(r"\d+(?=\D*$)", old)
    assert tail, old
    taken = {_key(i.number) for i in history.records.invoices} | {_key(old)}
    while True:
        digits = _digits(rng, min(len(tail[0]), 4)).rjust(len(tail[0]), "0")
        number = old[: tail.start()] + digits + old[tail.end() :]
        if _key(number) not in taken:
            return number


def _key(number: str) -> str:
    return "".join(c for c in number.upper() if c.isalnum())


def _company_name(rng: random.Random) -> str:
    start = rng.choice(wordlists.NAME_STARTS)
    end = rng.choice(wordlists.NAME_ENDS)
    return f"{rng.choice(wordlists.TRADES)} {start}{rng.choice('aeiou')}{end} SAS"


def _new_iban(rng: random.Random, history: History) -> str:
    company = history.records.suppliers[0].company
    return ids.fictitious_iban(rng, (company.vat_id or "FR")[:2], _digits(rng, 7), 9)


def _add_account(history: History, account: BankAccount) -> History:
    supplier = history.records.suppliers[0]
    supplier = supplier.model_copy(update={"accounts": (*supplier.accounts, account)})
    return _with_records(history, suppliers=(supplier,))


def _print_iban(history: History, iban: str) -> History:
    return change(history, lambda d: d.model_copy(update={"ibans": (_text(iban),)}))


# --- Second invoices --------------------------------------------------------------------------


def _register(history: History, invoice: RegisteredInvoice) -> History:
    return _with_records(history, invoices=(*history.records.invoices, invoice))


def _exact_duplicate(history: History, rng: random.Random) -> History:
    original = registered(history)
    number = original.number
    resent = rng.choice(
        (number, number.lower(), re.sub(r"[-/.]", " ", number), re.sub(r"[^0-9A-Za-z]", "", number))
    )
    result = change(history, lambda d: d.model_copy(update={"number": _text(resent)}))
    later = min(LAST_DAY, history.received_on + timedelta(days=rng.randint(1, 30)))
    return _register(result.model_copy(update={"received_on": later}), original)


def _without_earlier(history: History) -> History:
    """Drop the earlier invoices of the billed orders, and the goods they billed."""
    orders = set(history.billed_orders)
    gone = {b.ordered.article: b.earlier for b in billed(history)}
    receipts: list[GoodsReceipt] = []
    for receipt in history.records.receipts:
        lines: list[ReceiptLine] = []
        for line in receipt.lines:
            if receipt.order_number in orders:
                less = min(line.accepted, gone.get(line.article, Decimal(0)))
                gone[line.article] = gone.get(line.article, Decimal(0)) - less
                line = line.model_copy(update={"accepted": line.accepted - less})
            if line.accepted:
                lines.append(line)
        if lines:
            receipts.append(receipt.model_copy(update={"lines": tuple(lines)}))
    invoices = tuple(
        i for i in history.records.invoices if not orders & {x.order_number for x in i.lines}
    )
    return _with_records(history, receipts=tuple(receipts), invoices=invoices)


def _reissued_duplicate(history: History, rng: random.Random) -> History:
    original = registered(history)
    # Small quantities can hide within the tolerance of large earlier ones. Then drop those.
    if all(b.earlier + 2 * b.quantity <= b.accepted * b.tolerated for b in billed(history)):
        history = _without_earlier(history)
    number = new_number(rng, history)
    issued = min(LAST_DAY, original.issue_date + timedelta(days=rng.randint(3, 40)))
    received = max(history.received_on, issued + timedelta(days=rng.randint(0, 10)))
    update = {"number": _text(number), "issue_date": Field[date](value=issued)}
    result = change(history, lambda d: d.model_copy(update=update))
    result = result.model_copy(update={"received_on": min(LAST_DAY, received)})
    return _register(result, original)


# --- Price ------------------------------------------------------------------------------------


def _above(b: Billed, share: Decimal) -> Decimal:
    """A price over the 2% limit by about ``share`` of the agreed price."""
    step = _exponent(b.agreed)
    price = (b.agreed * (1 + share)).quantize(step, ROUND_CEILING)
    limit = b.agreed * Decimal("1.02")
    return price if price > limit else limit.quantize(step, ROUND_DOWN) + step


def _within(b: Billed) -> Decimal:
    """The highest price within 2%."""
    return (b.agreed * Decimal("1.02")).quantize(_exponent(b.agreed), ROUND_DOWN)


def _charge(doc: InvoiceDoc, label: str, amount: Decimal) -> InvoiceDoc:
    charge = Adjustment(
        kind=AdjustmentKind.CHARGE,
        label=_text(label),
        amount=num(amount),
        vat_rate=doc.lines[0].vat_rate,
    )
    return doc.model_copy(update={"adjustments": (*doc.adjustments, charge)})


def charges(doc: InvoiceDoc) -> Decimal:
    return sum(
        (of(a.amount) for a in doc.adjustments if a.kind is AdjustmentKind.CHARGE), Decimal(0)
    )


def _price_above_order(history: History, rng: random.Random) -> History:
    lines = billed(history)
    over_in_total = sum((b.quantity * (_within(b) - b.agreed) for b in lines), Decimal(0))
    draw = rng.random()
    if draw < 0.1:
        amount = 25 + _size(rng, CHARGE_EXCESS, CENT) - charges(document(history))
        return change_amounts(history, lambda d: _charge(d, "Frais de port", amount))
    if draw < 0.4 and over_in_total > 50:
        prices = {b.index: _within(b) for b in lines}
    else:
        chosen = rng.sample(lines, rng.randint(1, min(3, len(lines))))
        prices = {b.index: _above(b, _size(rng, PRICE_EXCESS, MILLI)) for b in chosen}

    def edit(doc: InvoiceDoc) -> InvoiceDoc:
        for index, price in prices.items():
            doc = _with_line(doc, index, unit_price=num(price))
        return doc

    return change_amounts(history, edit)


# --- Quantities -------------------------------------------------------------------------------


def _excess(rng: random.Random, b: Billed) -> Decimal:
    """How much goes beyond what may be billed."""
    if not b.measured:
        return _size(rng, PIECE_EXCESS, Decimal(1))
    share = _size(rng, QUANTITY_EXCESS, Decimal("0.0001"))
    return max((b.accepted * share).quantize(MILLI, ROUND_CEILING), MILLI)


def _round_up(b: Billed, quantity: Decimal) -> Decimal:
    return quantity.quantize(MILLI if b.measured else Decimal(1), ROUND_CEILING)


def _receive_only(history: History, b: Billed, quantity: Decimal) -> History:
    """The warehouse accepted only ``quantity`` of an article that had one delivery."""
    left = quantity
    receipts: list[GoodsReceipt] = []
    for receipt in history.records.receipts:
        lines: list[ReceiptLine] = []
        for line in receipt.lines:
            if receipt.order_number in history.billed_orders and line.article == b.ordered.article:
                accepted, left = left, Decimal(0)
                line = line.model_copy(update={"accepted": accepted})
            if line.accepted:
                lines.append(line)
        if lines:
            receipts.append(receipt.model_copy(update={"lines": tuple(lines)}))
    return _with_records(history, receipts=tuple(receipts))


def _quantity_above_receipt(history: History, rng: random.Random) -> History:
    lines = billed(history)
    draw = rng.random()
    untouched = [b for b in lines if not b.earlier and not b.spare]
    if untouched and draw < 0.15:  # not arrived at all
        return _receive_only(history, rng.choice(untouched), Decimal(0))
    if untouched and draw < 0.45:  # delivered short
        b = rng.choice(untouched)
        if b.measured:
            share = _size(rng, QUANTITY_EXCESS, Decimal("0.0001"))
            accepted = (b.quantity / (b.tolerated + share)).quantize(MILLI, ROUND_DOWN)
        else:
            accepted = max(b.quantity - _size(rng, PIECE_EXCESS, Decimal(1)), Decimal(0))
        return _receive_only(history, b, accepted)

    b = rng.choice(lines)
    quantity = _round_up(b, (b.accepted + b.spare) * b.tolerated + _excess(rng, b))
    # At the agreed price, so that more goods do not also break the total excess of R5.
    return change_amounts(
        history,
        lambda d: _with_line(
            d, b.index, quantity=num(quantity), unit_price=num(min(b.price, b.agreed))
        ),
    )


def _cumulative_overbilling(history: History, rng: random.Random) -> History:
    # One more invoice would leave an earlier twin of this one uncovered, which is R8's case.
    total = of(document(history).total_gross)
    if any(i.total_gross == total for i in history.records.invoices):
        history = _without_earlier(history)
    b = rng.choice(billed(history))
    limit = b.accepted * b.tolerated
    slack = limit + b.spare * b.tolerated - b.earlier - b.quantity
    step = MILLI if b.measured else Decimal(1)
    # The earlier invoice alone stays within the receipt.
    quantity = min(_round_up(b, slack + _excess(rng, b)), limit.quantize(step, ROUND_DOWN))
    doc = document(history)
    issued = doc.issue_date.value
    assert issued
    gross = add_up([(quantity, b.price, of(doc.lines[b.index].vat_rate))]).gross
    if gross == of(doc.total_gross):
        gross += Decimal("9.60")  # it had its own freight, so it is not a second copy
    earlier = RegisteredInvoice(
        number=new_number(rng, history),
        supplier_id=history.records.suppliers[0].supplier_id,
        issue_date=issued - timedelta(days=rng.randint(1, 15)),
        total_gross=gross,
        lines=(
            RegisteredLine(
                order_number=b.order.number,
                article=b.ordered.article,
                quantity=quantity,
                unit_price=b.price,
            ),
        ),
    )
    return _register(history, earlier)


# --- VAT and totals ---------------------------------------------------------------------------


def _wrong_vat_rate(history: History, rng: random.Random) -> History:
    lines = document(history).lines
    chosen = rng.randrange(len(lines))
    right = of(lines[chosen].vat_rate)
    wrong = rng.choice([r for r in FRENCH_RATES if r != right])
    every = rng.random() < 0.5  # every line that had this rate, or only one

    def edit(doc: InvoiceDoc) -> InvoiceDoc:
        for index, line in enumerate(doc.lines):
            if index == chosen or (every and of(line.vat_rate) == right):
                doc = _with_line(doc, index, vat_rate=num(wrong))
        return doc

    return change_amounts(history, edit)


def _totals_mismatch(history: History, rng: random.Random) -> History:
    history = change_amounts(history, lambda d: d)
    doc = document(history)
    equation = rng.choice(("line", "total_net", "base", "tax", "total_vat", "total_gross"))
    size = _size(rng, TOTALS_OFF, CENT)
    if equation == "total_vat":
        size += CENT * (len(doc.vat_table) - 1)  # the tolerance is a cent for each rate
    line = rng.randrange(len(doc.lines))
    row = rng.randrange(len(doc.vat_table))
    current = {
        "line": of(doc.lines[line].net),
        "total_net": of(doc.total_net),
        "base": of(doc.vat_table[row].base),
        "tax": of(doc.vat_table[row].tax),
        "total_vat": of(doc.total_vat),
        "total_gross": of(doc.total_gross),
    }[equation]
    off = -size if current > size and rng.random() < 0.5 else size

    def edit(d: InvoiceDoc) -> InvoiceDoc:
        match equation:
            case "base":
                rows = list(d.vat_table)
                base = of(rows[row].base) + off
                tax = cents(base * of(rows[row].rate) / 100)
                rows[row] = rows[row].model_copy(update={"base": num(base), "tax": num(tax)})
                vat = sum((of(r.tax) for r in rows), Decimal(0))
                update = {
                    "vat_table": tuple(rows),
                    "total_vat": num(vat),
                    "total_gross": num(of(d.total_net) + vat),
                }
                return d.model_copy(update=update)
            case "total_vat":
                vat = of(d.total_vat) + off
                update = {"total_vat": num(vat), "total_gross": num(of(d.total_net) + vat)}
                return d.model_copy(update=update)
            case _:
                position = {"line": line, "tax": row}.get(equation, 0)
                return recompute(d, (equation, position, off))

    return change(history, edit)


# --- Bank account, parties, orders ------------------------------------------------------------


def _changed_bank_account(history: History, rng: random.Random) -> History:
    iban = _new_iban(rng, history)
    day = history.received_on
    match rng.choice(("unknown", "unverified", "expired")):
        case "unverified":
            announced = day - timedelta(days=rng.randint(0, 30))
            history = _add_account(
                history, BankAccount(iban=iban, valid_from=announced, verified=False)
            )
        case "expired":
            ended = day - timedelta(days=rng.randint(1, 200))
            history = _add_account(
                history, BankAccount(iban=iban, valid_from=date(2021, 1, 1), valid_to=ended)
            )
        case _:
            pass
    return _print_iban(history, iban)


def _other_siren(rng: random.Random, history: History) -> str:
    ours = {history.records.buyer.siren, history.records.suppliers[0].company.siren}
    while True:
        siren = ids.siren("0" + _digits(rng, 7))
        if siren not in ours:
            return siren


def _supplier_id_mismatch(history: History, rng: random.Random) -> History:
    company = history.records.suppliers[0].company
    siren = _other_siren(rng, history)
    french = company.siren is not None
    kind = rng.choice(("siren", "siret", "vat_id", "name") if french else ("vat_id", "name"))
    if kind == "name":
        party = PartyFields(name=_text(_company_name(rng)))
        return change(history, lambda d: d.model_copy(update={"supplier": party}))
    match kind:
        case "siren":
            wrong = siren
        case "siret":
            wrong = ids.siret(siren, f"{rng.randint(1, 30):04d}")
        case _:
            country = (company.vat_id or "FR")[:2]
            make = {
                "DE": lambda: ids.german_vat_id(_digits(rng, 8)),
                "BE": lambda: ids.belgian_vat_id("0" + _digits(rng, 7)),
                "IT": lambda: ids.italian_vat_id(_digits(rng, 10)),
                "ES": lambda: ids.spanish_vat_id(_digits(rng, 7)),
            }
            wrong = make[country]() if country in make else ids.french_vat_id(siren)

    def edit(doc: InvoiceDoc) -> InvoiceDoc:
        supplier = doc.supplier.model_copy(update={kind: _text(wrong)})
        return doc.model_copy(update={"supplier": supplier})

    return change(history, edit)


def _wrong_buyer(history: History, rng: random.Random) -> History:
    siren = _other_siren(rng, history)
    name = rng.choice(
        (
            _company_name(rng),
            "Maison Vasseur Distribution",
            "Maison Vasseur Sud",
            "Maison Vassor",
            history.records.buyer.name,  # the same name at another company number
        )
    )
    buyer = PartyFields(
        name=_text(name), siren=_text(siren), vat_id=_text(ids.french_vat_id(siren))
    )
    return change(history, lambda d: d.model_copy(update={"buyer": buyer}))


def _order_missing_or_closed(history: History, rng: random.Random) -> History:
    number = rng.choice(history.billed_orders)
    records = history.records
    variant = rng.choice(("closed", "cancelled", "other supplier", "no order"))
    if variant == "no order":
        result = _with_records(
            history,
            orders=tuple(o for o in records.orders if o.number != number),
            receipts=tuple(r for r in records.receipts if r.order_number != number),
            invoices=tuple(
                i for i in records.invoices if number not in {x.order_number for x in i.lines}
            ),
        )
        return result.model_copy(update={"billed_orders": ()})
    updates: dict[str, dict[str, object]] = {
        "closed": {"status": OrderStatus.CLOSED},
        "cancelled": {"status": OrderStatus.CANCELLED},
        "other supplier": {"supplier_id": "SUP-9" + _digits(rng, 7)},
    }
    update = updates[variant]
    orders = tuple(o.model_copy(update=update) if o.number == number else o for o in records.orders)
    return _with_records(history, orders=orders)


# --- The two halves of a hybrid file ----------------------------------------------------------


def _as_facturx(history: History, rng: random.Random) -> History:
    if history.file_format is FileFormat.FACTURX:
        return history
    return history.model_copy(
        update={
            "file_format": FileFormat.FACTURX,
            "page": history.page or history.xml,
            "xml": history.xml or history.page,
            "layout": history.layout or rng.choice(MAIN.layouts),
        }
    )


def _lower_quantity(history: History, rng: random.Random) -> tuple[int, Decimal] | None:
    """A smaller quantity that no other open order could cover, so one half stays valid."""
    for b in rng.sample(billed(history), len(document(history).lines)):
        step = MILLI if b.measured else Decimal(1)
        lowest = max(b.spare * b.tolerated, b.quantity * Decimal("0.7")).quantize(step, ROUND_DOWN)
        steps = int((b.quantity - lowest) / step) - 1
        if steps >= 1:
            return b.index, b.quantity - step * rng.randint(1, steps)
    return None


def _xml_page_mismatch(history: History, rng: random.Random) -> History:
    history = _as_facturx(history, rng)
    company = history.records.suppliers[0].company
    fields = ["number", "date", "iban", "quantity", "price"]
    field = rng.choice([*fields, "siret"] if company.siren else fields)
    page_differs = rng.random() < 0.5

    def on_one_half(edit: Callable[[InvoiceDoc], InvoiceDoc]) -> History:
        half = "page" if page_differs else "xml"
        doc = history.page if page_differs else history.xml
        assert doc
        return history.model_copy(update={half: edit(doc)})

    lower = _lower_quantity(history, rng) if field == "quantity" else None
    match field:
        case "number":
            number = _text(new_number(rng, history))
            return on_one_half(lambda d: d.model_copy(update={"number": number}))
        case "date":
            issued = document(history).issue_date.value
            assert issued
            other = Field[date](value=issued - timedelta(days=rng.randint(1, 10)))
            return on_one_half(lambda d: d.model_copy(update={"issue_date": other}))
        case "siret":
            assert company.siren
            ours, theirs = (ids.siret(company.siren, f"{n:04d}") for n in rng.sample(range(99), 2))

            def establishment(siret: str) -> Callable[[InvoiceDoc], InvoiceDoc]:
                return lambda d: d.model_copy(
                    update={"supplier": d.supplier.model_copy(update={"siret": _text(siret)})}
                )

            history = change(history, establishment(ours))
            return on_one_half(establishment(theirs))
        case "iban":
            first = next(
                a.iban
                for a in history.records.suppliers[0].accounts
                if a.verified and a.valid_to is None
            )
            second = _new_iban(rng, history)
            history = _add_account(history, BankAccount(iban=second, valid_from=date(2021, 1, 1)))
            history = _print_iban(history, first)
            return on_one_half(lambda d: d.model_copy(update={"ibans": (_text(second),)}))
        case _ if lower:
            index, quantity = lower
            return on_one_half(lambda d: recompute(_with_line(d, index, quantity=num(quantity))))
        case _:
            b = rng.choice(billed(history))
            step = _exponent(b.price)
            less = (b.price * Decimal(rng.randint(5, 100)) / 1000).quantize(step)
            price = b.price - max(less, step)
            return on_one_half(lambda d: recompute(_with_line(d, b.index, unit_price=num(price))))


OPERATORS: dict[Problem, Callable[[History, random.Random], History]] = {
    Problem.EXACT_DUPLICATE: _exact_duplicate,
    Problem.REISSUED_DUPLICATE: _reissued_duplicate,
    Problem.PRICE_ABOVE_ORDER: _price_above_order,
    Problem.QUANTITY_ABOVE_RECEIPT: _quantity_above_receipt,
    Problem.CUMULATIVE_OVERBILLING: _cumulative_overbilling,
    Problem.WRONG_VAT_RATE: _wrong_vat_rate,
    Problem.TOTALS_MISMATCH: _totals_mismatch,
    Problem.CHANGED_BANK_ACCOUNT: _changed_bank_account,
    Problem.SUPPLIER_ID_MISMATCH: _supplier_id_mismatch,
    Problem.ORDER_MISSING_OR_CLOSED: _order_missing_or_closed,
    Problem.XML_PAGE_MISMATCH: _xml_page_mismatch,
    Problem.WRONG_BUYER: _wrong_buyer,
}


def apply(problem: Problem, history: History, rng: random.Random) -> History:
    """A clean history, changed so that the policy holds it for ``problem`` alone."""
    return OPERATORS[problem](history, rng)
