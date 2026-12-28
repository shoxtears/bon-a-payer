"""The label of a history: ``docs/POLICY.md`` applied to the facts.

Rules R1 to R9 judge every document that is present. R10 cannot be computed from general
facts; it is covered for the held-out and the unseen kinds only. The oracle reads ``page``, ``xml``,
``records``, ``received_on`` and ``billed_orders``, and of ``tags`` only ``title:`` and
``wording:``, which stand for what the document says about itself.
"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    CatalogueEntry,
    Field,
    History,
    InvoiceDoc,
    InvoiceLine,
    Model,
    PartyFields,
    PurchaseOrder,
    SupplierRecord,
    Unit,
)
from bap.foundry.kinds import CREDIT_NOTE_TITLE, PENALTY_LABELS, HeldOut, Problem
from bap.foundry.unseen import Unseen, kind_of

CENT = Decimal("0.01")
QUANTITY_TOLERANCE = Decimal("0.01")  # measured goods, share of the accepted quantity
PRICE_TOLERANCE = Decimal("0.02")  # share of the agreed price
EXCESS_LIMIT = Decimal("50.00")
CHARGES_LIMIT = Decimal("25.00")
LEGAL_FORMS = frozenset(
    ["sa", "sas", "sasu", "sarl", "eurl", "snc", "sci", "gmbh", "ag", "bv", "srl", "sl", "ltd"]
)


class Truth(Model):
    should_approve: bool
    broken_rules: tuple[str, ...]
    """Subset of "R1" to "R10", in the order of the policy."""
    problems: tuple[Problem | HeldOut | Unseen, ...] = ()
    """The kinds of problem that the facts show, sorted by name."""


def oracle(history: History) -> Truth:
    docs = tuple(doc for doc in (history.page, history.xml) if doc is not None)
    undue = _r10_undue(history)
    holds = {
        "R1": all(_r1_complete(doc) for doc in docs),
        "R2": all(_r2_buyer(history, d) and _r2_supplier(history, d) for d in docs),
        "R3": all(_r3_ordered(history, doc) for doc in docs),
        "R4": all(_r4_received_once(history, doc) for doc in docs),
        "R5": all(_r5_price(history, doc) for doc in docs),
        "R6": all(_r6_rates(history, d) and _r6_equations(d) for d in docs),
        "R7": all(_r7_bank_account(history, doc) for doc in docs),
        "R8": all(_r8_earlier(history, doc) is None for doc in docs),
        "R9": _r9_halves_agree(history.page, history.xml),
        "R10": not undue,
    }
    broken = tuple(rule for rule, ok in holds.items() if not ok)
    problems: set[Problem | HeldOut | Unseen] = set(undue)
    for doc in docs:
        problems |= _problems(history, doc)
    if not holds["R9"]:
        problems.add(Problem.XML_PAGE_MISMATCH)
    return Truth(should_approve=not broken, broken_rules=broken, problems=tuple(sorted(problems)))


def _problems(history: History, doc: InvoiceDoc) -> set[Problem]:
    """Which kinds of problem one document shows. A rule that several kinds can break is
    traced to the facts; a consequence of another kind is not reported twice."""
    found: set[Problem] = set()
    if not _r2_buyer(history, doc):
        found.add(Problem.WRONG_BUYER)
    if not _r2_supplier(history, doc):
        found.add(Problem.SUPPLIER_ID_MISMATCH)
    duplicate = _r8_earlier(history, doc)
    if duplicate:
        found.add(duplicate)
    elif _billed_orders(history):
        found |= _r4_kinds(history, doc)
    # Quantities that are not covered also leave no set of orders that fits. That is R4's kind.
    if not _r3_ordered(history, doc) and (
        not _r3_named(history, doc) or _r4_received_once(history, doc)
    ):
        found.add(Problem.ORDER_MISSING_OR_CLOSED)
    if not _r5_price(history, doc):
        found.add(Problem.PRICE_ABOVE_ORDER)
    if not _r6_rates(history, doc):
        found.add(Problem.WRONG_VAT_RATE)
    if not _r6_equations(doc):
        found.add(Problem.TOTALS_MISMATCH)
    if not _r7_bank_account(history, doc):
        found.add(Problem.CHANGED_BANK_ACCOUNT)
    return found


# --- Comparing --------------------------------------------------------------------------------


def _round(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, ROUND_HALF_UP)


def _within_cent(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= CENT


def _number(text: str) -> str:
    """Invoice and order numbers: upper case, letters and digits only."""
    return "".join(c for c in text.upper() if c.isalnum())


def _words(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", text.casefold())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    # Dots are dropped so that "S.A.S." reads as the legal form "sas".
    return re.sub(r"[\W_]+", " ", plain.replace(".", "")).split()


def _company_name(text: str) -> str:
    return " ".join(word for word in _words(text) if word not in LEGAL_FORMS)


def _compact(text: str) -> str:
    """Identifiers and IBANs as compared: no spaces, upper case."""
    return "".join(text.split()).upper()


# --- Facts ------------------------------------------------------------------------------------


def _supplier(history: History) -> SupplierRecord:
    """A history has exactly one supplier."""
    return history.records.suppliers[0]


def _billed_orders(history: History) -> list[PurchaseOrder]:
    return [o for o in history.records.orders if o.number in history.billed_orders]


def _article(history: History, line: InvoiceLine) -> str:
    """The article code, found by description when the line shows none."""
    if line.article.value is not None:
        return line.article.value
    description = _words(line.description.value or "")
    for order in (*_billed_orders(history), *history.records.orders):
        for ordered in order.lines:
            if _words(ordered.description) == description:
                return ordered.article
    for entry in history.records.catalogue:
        if _words(entry.description) == description:
            return entry.article
    return " ".join(description)


def quantities_of(history: History, doc: InvoiceDoc) -> dict[str, Decimal]:
    """The billed quantity of each article."""
    total: defaultdict[str, Decimal] = defaultdict(Decimal)
    for line in doc.lines:
        if line.quantity.value is not None:
            total[_article(history, line)] += line.quantity.value
    return dict(total)


def _catalogue_entry(history: History, article: str, day: date) -> CatalogueEntry | None:
    supplier_id = _supplier(history).supplier_id
    for entry in history.records.catalogue:
        if (
            entry.supplier_id == supplier_id
            and entry.article == article
            and entry.valid_from <= day
            and (entry.valid_to is None or day <= entry.valid_to)
        ):
            return entry
    return None


def _order_price(history: History, order: PurchaseOrder, article: str) -> Decimal | None:
    """What this order agreed for the article, the highest if it lists it twice."""
    prices: list[Decimal] = []
    for line in order.lines:
        if line.article != article:
            continue
        if line.unit_price is not None:
            prices.append(line.unit_price)
        elif entry := _catalogue_entry(history, article, order.ordered_on):
            prices.append(entry.unit_price)
    return max(prices, default=None)


def _agreed_price(history: History, article: str) -> Decimal | None:
    """The highest agreed price among the billed orders that carry the article."""
    prices = (_order_price(history, order, article) for order in _billed_orders(history))
    return max((price for price in prices if price is not None), default=None)


def _stock(history: History, orders: set[str]) -> dict[str, tuple[Decimal, Decimal]]:
    """Per article of ``orders``: the quantity that may be billed, and what already was."""
    accepted: defaultdict[str, Decimal] = defaultdict(Decimal)
    for receipt in history.records.receipts:
        if receipt.order_number in orders:
            for received in receipt.lines:
                accepted[received.article] += received.accepted
    earlier: defaultdict[str, Decimal] = defaultdict(Decimal)
    supplier_id = _supplier(history).supplier_id
    for invoice in history.records.invoices:
        if invoice.supplier_id == supplier_id:
            for line in invoice.lines:
                if line.order_number in orders:
                    earlier[line.article] += line.quantity
    measured = {
        line.article
        for order in history.records.orders
        if order.number in orders
        for line in order.lines
        if line.unit is not Unit.PIECE
    }
    stock: defaultdict[str, tuple[Decimal, Decimal]] = defaultdict(lambda: (Decimal(0), Decimal(0)))
    for article in {*accepted, *earlier}:
        limit = accepted[article]
        if article in measured:
            limit += limit * QUANTITY_TOLERANCE
        stock[article] = (limit, earlier[article])
    return stock


def _covered(history: History, billed_now: dict[str, Decimal], orders: set[str]) -> bool:
    """Whether the receipts of ``orders`` cover this invoice and all earlier ones against them."""
    stock = _stock(history, orders)
    return all(
        quantity + stock[article][1] <= stock[article][0]
        for article, quantity in billed_now.items()
    )


# --- The rules --------------------------------------------------------------------------------


def _r1_complete(doc: InvoiceDoc) -> bool:
    required = (doc.number, doc.issue_date, doc.supplier.name, doc.total_gross)
    return all(field.is_read for field in required) and any(
        line.quantity.is_read and line.net.is_read for line in doc.lines
    )


def _is_siret(text: str) -> bool:
    return len(text) == 14 and text.isascii() and text.isdigit()


def _identifiers_match(
    party: PartyFields, siren: str | None, vat_id: str | None, name: str
) -> bool:
    """Every identifier shown is the one on record; without any, the name is."""
    shown: list[bool] = []
    if party.siren.value is not None:
        shown.append(siren is not None and _compact(party.siren.value) == siren)
    if party.siret.value is not None:
        siret = _compact(party.siret.value)
        shown.append(siren is not None and siret[:9] == siren and _is_siret(siret))
    if party.vat_id.value is not None:
        shown.append(vat_id is not None and _compact(party.vat_id.value) == vat_id)
    if shown:
        return all(shown)
    return _company_name(party.name.value or "") == _company_name(name)


def _r2_buyer(history: History, doc: InvoiceDoc) -> bool:
    buyer = history.records.buyer
    return _identifiers_match(doc.buyer, buyer.siren, buyer.vat_id, buyer.name)


def _r2_supplier(history: History, doc: InvoiceDoc) -> bool:
    supplier = _supplier(history).company
    return _identifiers_match(doc.supplier, supplier.siren, supplier.vat_id, supplier.name)


def _stated_orders(doc: InvoiceDoc) -> Iterable[str]:
    fields = (*doc.order_references, *(line.order_reference for line in doc.lines))
    return (_number(field.value) for field in fields if field.value is not None)


def _r3_named(history: History, doc: InvoiceDoc) -> bool:
    """The billed orders can be billed, and a number on the books names one of them."""
    billed = _billed_orders(history)
    if not billed or len(billed) != len(history.billed_orders):
        return False
    supplier_id = _supplier(history).supplier_id
    if any(o.supplier_id != supplier_id or o.status != "open" for o in billed):
        return False
    ordered = {line.article for order in billed for line in order.lines}
    if any(_article(history, line) not in ordered for line in doc.lines):
        return False
    on_books = {_number(o.number) for o in history.records.orders}
    named_billed = {_number(o.number) for o in billed}
    return all(n in named_billed for n in _stated_orders(doc) if n in on_books)


def _needs_search(history: History, doc: InvoiceDoc) -> bool:
    """The invoice names no order, or a number that is not on our books."""
    on_books = {_number(o.number) for o in history.records.orders}
    stated = set(_stated_orders(doc))
    return not stated or not stated <= on_books


def _fitting_sets(history: History, doc: InvoiceDoc) -> list[set[str]]:
    """The sets of open orders that satisfy R3 and R4 and have no order to spare."""
    supplier_id = _supplier(history).supplier_id
    candidates = [
        o.number
        for o in history.records.orders
        if o.supplier_id == supplier_id and o.status == "open"
    ]

    def satisfies(orders: tuple[str, ...]) -> bool:
        trial = history.model_copy(update={"billed_orders": orders})
        return _r3_named(trial, doc) and _r4_received_once(trial, doc)

    return [
        set(orders)
        for size in range(1, len(candidates) + 1)
        for orders in combinations(candidates, size)
        if satisfies(orders)
        and not any(satisfies(tuple(o for o in orders if o != left_out)) for left_out in orders)
    ]


def _r3_ordered(history: History, doc: InvoiceDoc) -> bool:
    if not _r3_named(history, doc):
        return False
    if not _needs_search(history, doc):
        return True
    return _fitting_sets(history, doc) == [set(history.billed_orders)]


def _r4_received_once(history: History, doc: InvoiceDoc) -> bool:
    if any(line.quantity.value is not None and line.quantity.value <= 0 for line in doc.lines):
        return False
    return _covered(history, quantities_of(history, doc), set(history.billed_orders))


def _r4_kinds(history: History, doc: InvoiceDoc) -> set[Problem]:
    """Too much on this invoice alone, or only together with the earlier ones."""
    stock = _stock(history, set(history.billed_orders))
    kinds: set[Problem] = set()
    for article, quantity in quantities_of(history, doc).items():
        limit, earlier = stock[article]
        if quantity > limit:
            kinds.add(Problem.QUANTITY_ABOVE_RECEIPT)
        elif quantity + earlier > limit:
            kinds.add(Problem.CUMULATIVE_OVERBILLING)
    return kinds


def _unit_price(line: InvoiceLine) -> Decimal | None:
    price = line.unit_price.value
    if price is None and line.net.value is not None and line.quantity.value:
        price = line.net.value / line.quantity.value
    return price


def _cost(history: History, article: str, lines: list[InvoiceLine]) -> Decimal | None:
    """What the billed orders agreed for the billed quantity of an article, placed on them."""
    priced = [
        (price, order)
        for order in _billed_orders(history)
        if (price := _order_price(history, order, article)) is not None
    ]
    if not priced:
        return None
    priced.sort(key=lambda p: (-p[0], p[1].ordered_on, _number(p[1].number)))
    room: dict[str, Decimal] = {}
    for _, order in priced:
        limit, earlier = _stock(history, {order.number}).get(article, (Decimal(0), Decimal(0)))
        room[_number(order.number)] = max(limit - earlier, Decimal(0))
    placed: defaultdict[str, Decimal] = defaultdict(Decimal)

    def place(number: str, quantity: Decimal) -> Decimal:
        """Put as much as fits on the order and return the rest."""
        fits = min(quantity, room[number])
        room[number] -= fits
        placed[number] += fits
        return quantity - fits

    others = Decimal(0)
    for line in lines:
        quantity = line.quantity.value
        if quantity is None or quantity <= 0:
            continue  # R1 or R4
        named = _number(line.order_reference.value or "")
        others += place(named, quantity) if named in room else quantity
    for _, order in priced:
        others = place(_number(order.number), others)
    cost = sum((placed[_number(o.number)] * price for price, o in priced), Decimal(0))
    return cost + others * priced[-1][0]


def _r5_within_cost(history: History, doc: InvoiceDoc) -> bool:
    """No article costs more than the billed orders agreed for it together."""
    by_article: defaultdict[str, list[InvoiceLine]] = defaultdict(list)
    for line in doc.lines:
        by_article[_article(history, line)].append(line)
    above_in_all = Decimal(0)
    for article, lines in by_article.items():
        cost = _cost(history, article, lines)
        if cost is None:
            continue  # on no billed order, which breaks R3
        amount = sum(
            (
                (line.quantity.value or Decimal(0)) * (_unit_price(line) or Decimal(0))
                for line in lines
            ),
            Decimal(0),
        )
        above = max(amount - cost, Decimal(0))
        if above > cost * PRICE_TOLERANCE:
            return False
        above_in_all += above
    return above_in_all <= EXCESS_LIMIT


def _r5_price(history: History, doc: InvoiceDoc) -> bool:
    if doc.currency.value not in (None, "EUR"):
        return False
    excess = Decimal(0)
    for line in doc.lines:
        price = _unit_price(line)
        if price is not None and price < 0:
            return False
        agreed = _agreed_price(history, _article(history, line))
        if price is None or agreed is None or price <= agreed:
            continue  # an article that is on no billed order breaks R3
        if price - agreed > agreed * PRICE_TOLERANCE:
            return False
        excess += (line.quantity.value or Decimal(0)) * (price - agreed)
    charges = sum(
        (a.amount.value or Decimal(0) for a in doc.adjustments if a.kind is AdjustmentKind.CHARGE),
        Decimal(0),
    )
    return excess <= EXCESS_LIMIT and charges <= CHARGES_LIMIT and _r5_within_cost(history, doc)


def _r6_equations(doc: InvoiceDoc) -> bool:
    return (
        _r6_line_amounts(doc)
        and _r6_total_before_vat(doc)
        and _r6_vat_table(doc)
        and _r6_total_with_vat(doc)
    )


def _r6_rates(history: History, doc: InvoiceDoc) -> bool:
    issued = doc.issue_date.value
    if issued is None:
        return True  # R1
    for line in doc.lines:
        entry = _catalogue_entry(history, _article(history, line), issued)
        if entry is None or line.vat_rate.value not in (None, entry.vat_rate):
            return False
    line_rates = {line.vat_rate.value for line in doc.lines}
    return all(a.vat_rate.value in (None, *line_rates) for a in doc.adjustments)


def _r6_line_amounts(doc: InvoiceDoc) -> bool:
    for line in doc.lines:
        quantity, price, net = line.quantity.value, line.unit_price.value, line.net.value
        if quantity is None or price is None or net is None:
            continue
        if not _within_cent(net, _round(quantity * price)):
            return False
    return True


def _signed(adjustment: Adjustment) -> Decimal:
    amount = adjustment.amount.value or Decimal(0)
    return amount if adjustment.kind is AdjustmentKind.CHARGE else -amount


def _r6_total_before_vat(doc: InvoiceDoc) -> bool:
    if doc.total_net.value is None:
        return True
    expected = sum((line.net.value or Decimal(0) for line in doc.lines), Decimal(0))
    expected += sum((_signed(a) for a in doc.adjustments), Decimal(0))
    return _within_cent(doc.total_net.value, expected)


def _r6_vat_table(doc: InvoiceDoc) -> bool:
    bases: defaultdict[Decimal, Decimal] = defaultdict(Decimal)
    for line in doc.lines:
        if line.vat_rate.value is not None:
            bases[line.vat_rate.value] += line.net.value or Decimal(0)
    for adjustment in doc.adjustments:
        if adjustment.vat_rate.value is not None:
            bases[adjustment.vat_rate.value] += _signed(adjustment)
    billed_rates = set(bases)
    for row in doc.vat_table:
        rate, base, tax = row.rate.value, row.base.value, row.tax.value
        if rate is None:
            continue
        if rate not in billed_rates and (base or tax):
            return False
        if base is not None:
            if not _within_cent(base, bases[rate]):
                return False
            bases[rate] = base
        if (
            tax is not None
            and base is not None
            and not _within_cent(tax, _round(base * rate / 100))
        ):
            return False
    if doc.total_vat.value is None:
        return True
    expected = sum((_round(base * rate / 100) for rate, base in bases.items()), Decimal(0))
    return abs(doc.total_vat.value - expected) <= CENT * len(billed_rates)


def _r6_total_with_vat(doc: InvoiceDoc) -> bool:
    net, vat, gross = doc.total_net.value, doc.total_vat.value, doc.total_gross.value
    if net is None or vat is None or gross is None:
        return True
    return _within_cent(gross, net + vat)


def _r7_bank_account(history: History, doc: InvoiceDoc) -> bool:
    day = history.received_on
    valid = {
        _compact(account.iban)
        for account in _supplier(history).accounts
        if account.verified
        and account.valid_from <= day
        and (account.valid_to is None or day <= account.valid_to)
    }
    return all(_compact(field.value) in valid for field in doc.ibans if field.value is not None)


def _r8_earlier(history: History, doc: InvoiceDoc) -> Problem | None:
    """Which kind of second invoice this is, if it is one."""
    supplier_id = _supplier(history).supplier_id
    number = _number(doc.number.value or "")
    quantities = quantities_of(history, doc)
    reissued = False
    for earlier in history.records.invoices:
        if earlier.supplier_id != supplier_id:
            continue
        if _number(earlier.number) == number:
            return Problem.EXACT_DUPLICATE
        theirs: defaultdict[str, Decimal] = defaultdict(Decimal)
        for line in earlier.lines:
            theirs[line.article] += line.quantity
        if earlier.total_gross == doc.total_gross.value and dict(theirs) == quantities:
            orders = set(history.billed_orders) | {line.order_number for line in earlier.lines}
            if not _covered(history, quantities, orders):
                reissued = True
    return Problem.REISSUED_DUPLICATE if reissued else None


def _r10_undue(history: History) -> set[HeldOut | Unseen]:
    """What the held-out and unseen kinds charge although Maison Vasseur does not owe it."""
    undue: set[HeldOut | Unseen] = set()
    if kind := kind_of(history):
        undue.add(kind)
    if f"title:{CREDIT_NOTE_TITLE}" in history.tags:
        undue.add(HeldOut.CREDIT_NOTE)
    for doc in (history.page, history.xml):
        if doc and any(a.label.value in PENALTY_LABELS for a in doc.adjustments):
            undue.add(HeldOut.LATE_PENALTY)
    return undue


@dataclass(frozen=True)
class _Shared:
    """The values of one half that R9 compares. None or empty means not shown."""

    values: tuple[object, ...]
    lines: tuple[tuple[object, ...], ...]


def _shared(doc: InvoiceDoc) -> _Shared:
    def text(field: Field[str]) -> str | None:
        return None if field.value is None else _compact(field.value)

    number = doc.number.value
    parties = (doc.supplier, doc.buyer)
    return _Shared(
        values=(
            None if number is None else _number(number),
            doc.issue_date.value,
            doc.currency.value,
            *(text(f) for p in parties for f in (p.siren, p.siret, p.vat_id)),
            frozenset(_stated_orders(doc)) or None,
            frozenset(_compact(f.value) for f in doc.ibans if f.value is not None) or None,
            doc.total_net.value,
            doc.total_vat.value,
            doc.total_gross.value,
        ),
        lines=tuple(
            (line.article.value, line.quantity.value, line.unit_price.value, line.net.value)
            for line in doc.lines
        ),
    )


def _agree(page: tuple[object, ...], xml: tuple[object, ...]) -> bool:
    return all(a is None or b is None or a == b for a, b in zip(page, xml, strict=True))


def _r9_halves_agree(page: InvoiceDoc | None, xml: InvoiceDoc | None) -> bool:
    if page is None or xml is None:
        return True
    ours, theirs = _shared(page), _shared(xml)
    return (
        _agree(ours.values, theirs.values)
        and len(ours.lines) == len(theirs.lines)
        and all(_agree(a, b) for a, b in zip(ours.lines, theirs.lines, strict=True))
    )
