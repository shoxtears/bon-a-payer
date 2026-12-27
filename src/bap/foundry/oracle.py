"""The label of a history: ``docs/POLICY.md`` applied to the facts.

Rules R1 to R9 judge every document that is present. R10 cannot be computed from the facts.
The oracle reads ``page``, ``xml``, ``records``, ``received_on`` and ``billed_orders`` only.
"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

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
    """Subset of "R1" to "R9", sorted."""


def oracle(history: History) -> Truth:
    docs = tuple(doc for doc in (history.page, history.xml) if doc is not None)
    holds = {
        "R1": all(_r1_complete(doc) for doc in docs),
        "R2": all(_r2_parties(history, doc) for doc in docs),
        "R3": all(_r3_ordered(history, doc) for doc in docs),
        "R4": all(_r4_received_once(history, doc) for doc in docs),
        "R5": all(_r5_price(history, doc) for doc in docs),
        "R6": all(_r6_vat_and_totals(history, doc) for doc in docs),
        "R7": all(_r7_bank_account(history, doc) for doc in docs),
        "R8": all(_r8_not_a_second_one(history, doc) for doc in docs),
        "R9": _r9_halves_agree(history.page, history.xml),
    }
    broken = tuple(sorted(rule for rule, ok in holds.items() if not ok))
    return Truth(should_approve=not broken, broken_rules=broken)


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


def _quantities(history: History, doc: InvoiceDoc) -> dict[str, Decimal]:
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


def _agreed_price(history: History, article: str) -> Decimal | None:
    """The highest agreed price among the billed orders that carry the article."""
    prices: list[Decimal] = []
    for order in _billed_orders(history):
        for line in order.lines:
            if line.article != article:
                continue
            if line.unit_price is not None:
                prices.append(line.unit_price)
            elif entry := _catalogue_entry(history, article, order.ordered_on):
                prices.append(entry.unit_price)
    return max(prices, default=None)


def _covered(history: History, billed_now: dict[str, Decimal], orders: set[str]) -> bool:
    """Whether the receipts of ``orders`` cover this invoice and all earlier ones against them."""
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
    for article, quantity in billed_now.items():
        limit = accepted[article]
        if article in measured:
            limit += limit * QUANTITY_TOLERANCE
        if quantity + earlier[article] > limit:
            return False
    return True


# --- The rules --------------------------------------------------------------------------------


def _r1_complete(doc: InvoiceDoc) -> bool:
    required = (doc.number, doc.issue_date, doc.supplier.name, doc.total_gross)
    return all(field.is_read for field in required) and any(
        line.quantity.is_read and line.net.is_read for line in doc.lines
    )


def _identifiers_match(
    party: PartyFields, siren: str | None, vat_id: str | None, name: str
) -> bool:
    """Every identifier shown is the one on record; without any, the name is."""
    shown: list[bool] = []
    if party.siren.value is not None:
        shown.append(siren is not None and _compact(party.siren.value) == siren)
    if party.siret.value is not None:
        shown.append(siren is not None and _compact(party.siret.value)[:9] == siren)
    if party.vat_id.value is not None:
        shown.append(vat_id is not None and _compact(party.vat_id.value) == vat_id)
    if shown:
        return all(shown)
    return _company_name(party.name.value or "") == _company_name(name)


def _r2_parties(history: History, doc: InvoiceDoc) -> bool:
    buyer = history.records.buyer
    supplier = _supplier(history).company
    return _identifiers_match(
        doc.buyer, buyer.siren, buyer.vat_id, buyer.name
    ) and _identifiers_match(doc.supplier, supplier.siren, supplier.vat_id, supplier.name)


def _stated_orders(doc: InvoiceDoc) -> Iterable[str]:
    fields = (*doc.order_references, *(line.order_reference for line in doc.lines))
    return (_number(field.value) for field in fields if field.value is not None)


def _r3_ordered(history: History, doc: InvoiceDoc) -> bool:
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


def _r4_received_once(history: History, doc: InvoiceDoc) -> bool:
    return _covered(history, _quantities(history, doc), set(history.billed_orders))


def _r5_price(history: History, doc: InvoiceDoc) -> bool:
    if doc.currency.value not in (None, "EUR"):
        return False
    excess = Decimal(0)
    for line in doc.lines:
        price = line.unit_price.value
        if price is None and line.net.value is not None and line.quantity.value:
            price = line.net.value / line.quantity.value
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
    return excess <= EXCESS_LIMIT and charges <= CHARGES_LIMIT


def _r6_vat_and_totals(history: History, doc: InvoiceDoc) -> bool:
    return (
        _r6_rates(history, doc)
        and _r6_line_amounts(doc)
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
    for row in doc.vat_table:
        rate, base, tax = row.rate.value, row.base.value, row.tax.value
        if rate is None:
            continue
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
    return abs(doc.total_vat.value - expected) <= CENT * len(bases)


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


def _r8_not_a_second_one(history: History, doc: InvoiceDoc) -> bool:
    supplier_id = _supplier(history).supplier_id
    number = _number(doc.number.value or "")
    quantities = _quantities(history, doc)
    for earlier in history.records.invoices:
        if earlier.supplier_id != supplier_id:
            continue
        if _number(earlier.number) == number:
            return False
        theirs: defaultdict[str, Decimal] = defaultdict(Decimal)
        for line in earlier.lines:
            theirs[line.article] += line.quantity
        if earlier.total_gross == doc.total_gross.value and dict(theirs) == quantities:
            orders = set(history.billed_orders) | {line.order_number for line in earlier.lines}
            if not _covered(history, quantities, orders):
                return False
    return True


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
