"""What identifies a posting, what is sent, and what the ERP holds of it. No I/O."""

import base64
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from bap.contracts import (
    CheckResult,
    CheckStatus,
    Field,
    InvoiceDoc,
    InvoiceLine,
    InvoiceReading,
    Money,
    OrderLink,
    PostingRequest,
    Records,
    RegisteredInvoice,
)
from bap.erp_client import LedgerEntry
from bap.match.normalise import reference
from bap.match.values import money, plain, read_number, read_text, shown
from bap.workflow.allocate import allocate, derived_price
from bap.workflow.models import Values


def values_of(doc: InvoiceDoc, supplier_id: str | None) -> Values:
    return Values(
        supplier_id=supplier_id,
        number=doc.number.value or None,
        issue_date=doc.issue_date.value,
        currency=doc.currency.value,
        total_net=doc.total_net.value,
        total_vat=doc.total_vat.value,
        total_gross=doc.total_gross.value,
    )


def with_values(reading: InvoiceReading, corrections: Values) -> InvoiceReading:
    """The reading with a person's corrections in both halves, so that the checks see them."""
    changes = corrections.model_dump(exclude_none=True, exclude={"supplier_id"})

    def corrected(doc: InvoiceDoc | None) -> InvoiceDoc | None:
        if doc is None:
            return None
        fields = {
            name: Field[object](value=value, evidence=getattr(doc, name).evidence)
            for name, value in changes.items()
        }
        return doc.model_copy(update=fields)

    return reading.model_copy(
        update={"page": corrected(reading.page), "xml": corrected(reading.xml)}
    )


def with_our_rows(records: Records, ours: Sequence[PostingRequest]) -> Records:
    """The books with these postings of ours added as registered invoices.

    The caller leaves out those the ERP is known to show. Nothing is recognised in the ERP by
    number and total: another invoice may have both.
    """
    added = tuple(
        RegisteredInvoice(
            number=r.invoice_number,
            supplier_id=r.supplier_id,
            issue_date=r.issue_date,
            total_gross=r.total_gross.amount,
            lines=r.lines,
        )
        for r in ours
    )
    return records.model_copy(update={"invoices": records.invoices + added})


def worse(seen: Sequence[CheckResult], now: Sequence[CheckResult]) -> list[CheckResult]:
    """The checks that are now failed or missing and were not, or were for another reason."""
    before = {check.name: (check.status, check.reason) for check in seen}
    return [
        check
        for check in now
        if check.status in (CheckStatus.FAILED, CheckStatus.MISSING)
        and before.get(check.name) != (check.status, check.reason)
    ]


def business_key(values: Values) -> str:
    """Supplier, normalised number, currency and total. The values must be complete."""
    assert values.number is not None
    assert values.total_gross is not None
    total = format(values.total_gross.normalize(), "f")
    return f"{values.supplier_id}|{reference(values.number)}|{values.currency}|{total}"


def reference_for(key: str) -> str:
    """80 bits of the key's hash, in letters and digits that survive being retyped."""
    code = base64.b32encode(hashlib.sha256(key.encode()).digest()[:10]).decode()
    return f"BAP-{code[:8]}-{code[8:]}"


def payload_hash(request: PostingRequest) -> str:
    canonical = json.dumps(
        request.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def build_request(
    values: Values, doc: InvoiceDoc, link: OrderLink | None, records: Records
) -> PostingRequest:
    """The values must be complete.

    Only the supplier's own orders are booked against, even if a person approves an invoice
    that names another supplier's order.
    """
    assert not values.missing()
    assert values.supplier_id is not None
    assert values.number is not None
    assert values.issue_date is not None
    assert values.currency is not None
    assert values.total_net is not None
    assert values.total_vat is not None
    assert values.total_gross is not None
    stated = [f.value for f in doc.order_references]
    stated += [line.order_reference.value for line in doc.lines]
    named = {reference(number) for number in stated if number}
    if link is not None:
        named |= {reference(number) for number in link.order_numbers}
    billed = sorted(
        (
            order
            for order in records.orders
            if order.supplier_id == values.supplier_id and reference(order.number) in named
        ),
        key=lambda order: (order.ordered_on, order.number),
    )
    key = business_key(values)
    return PostingRequest(
        business_key=key,
        reference=reference_for(key),
        supplier_id=values.supplier_id,
        invoice_number=values.number,
        issue_date=values.issue_date,
        order_numbers=tuple(order.number for order in billed),
        lines=allocate(doc.lines, billed, records, values.supplier_id),
        total_net=Money(amount=values.total_net, currency=values.currency),
        total_vat=Money(amount=values.total_vat, currency=values.currency),
        total_gross=Money(amount=values.total_gross, currency=values.currency),
    )


@dataclass(frozen=True)
class _Billed:
    """One invoice line with a quantity and a price, as ``not_booked`` reads it."""

    position: int
    article: str | None
    description: str | None
    quantity: Decimal
    price: Decimal


def _price_of(line: InvoiceLine, quantity: Decimal) -> Decimal | None:
    stated = read_number(line.unit_price)
    if stated is not None:
        return stated
    net = read_number(line.net)
    return None if net is None else derived_price(net, quantity)


def _short(lines: Sequence[_Billed], booked: Decimal, currency: str) -> str:
    positions = [str(line.position) for line in lines]
    named = ", ".join(dict.fromkeys(shown(x.article or x.description or "") for x in lines))
    label = (
        f"Line {positions[0]}"
        if len(lines) == 1
        else f"Lines {', '.join(positions[:-1])} and {positions[-1]}"
    )
    label += f" ({named})" if named else ""
    total = sum((line.quantity for line in lines), Decimal(0))
    return (
        f"{label}: billed {plain(total)} at {money(lines[0].price)} {currency}, "
        f"booked {plain(booked)}"
    )


def not_booked(doc: InvoiceDoc, request: PostingRequest) -> tuple[str, ...]:
    """One sentence for every billed quantity that the request does not hold.

    This reads the document and the request again, without ``allocate``, so that it can notice
    a mistake made there. A line without an article code may be booked under any article.

    A line with a quantity whose unit price was not read is always named, with the price
    derived for it, so that nothing with a derived price is sent without a person.
    """
    currency = request.total_gross.currency
    held: dict[tuple[str, Decimal], Decimal] = {}
    for row in request.lines:
        key = (row.article.strip(), row.unit_price)
        held[key] = held.get(key, Decimal(0)) + row.quantity

    found: list[tuple[int, str]] = []
    coded: dict[tuple[str, Decimal], list[_Billed]] = {}
    nameless: dict[Decimal, list[_Billed]] = {}
    for position, line in enumerate(doc.lines, start=1):
        article, description = read_text(line.article), read_text(line.description)
        what = shown(article or description or "")
        label = f"Line {position}" + (f" ({what})" if what else "")
        quantity = read_number(line.quantity)
        if quantity is None:
            found.append((position, f"{label}: the quantity was not read, so it is not booked"))
        elif quantity:
            price = _price_of(line, quantity)
            if price is None:
                found.append((position, f"{label}: no unit price was read, so it is not booked"))
                continue
            if read_number(line.unit_price) is None:
                sentence = (
                    f"{label}: no unit price was read, it is booked at {money(price)} {currency} "
                    "(net by quantity)"
                )
                found.append((position, sentence))
            billed = _Billed(position, article, description, quantity, price)
            if article is None:
                nameless.setdefault(price, []).append(billed)
            else:
                coded.setdefault((article, price), []).append(billed)

    # lines with a code claim their article first; the others take what is left at their price
    for key, lines in coded.items():
        wanted = sum((line.quantity for line in lines), Decimal(0))
        rest = held.get(key, Decimal(0)) - wanted
        if rest < 0:
            found.append((lines[0].position, _short(lines, wanted + rest, currency)))
        held[key] = max(rest, Decimal(0))
    for price, lines in nameless.items():
        wanted = sum((line.quantity for line in lines), Decimal(0))
        keys = [key for key in held if key[1] == price]
        available = sum((held[key] for key in keys), Decimal(0))
        if available < wanted:
            found.append((lines[0].position, _short(lines, available, currency)))
        for key in keys:
            taken = min(held[key], wanted)
            held[key] -= taken
            wanted -= taken

    sentences = [sentence for _, sentence in sorted(found, key=lambda item: item[0])]
    sentences += [
        f"The posting books {plain(quantity)} of {shown(article)} at {money(price)} {currency} "
        "that no line bills"
        for (article, price), quantity in held.items()
        if quantity
    ]
    return tuple(sentences)


def differences(request: PostingRequest, entry: LedgerEntry) -> str:
    """What the ERP's entry says instead of what we sent. Empty when they agree."""
    found: list[str] = []
    for name, ours, theirs in (
        ("supplier", request.supplier_id, entry.supplier_id),
        ("number", request.invoice_number, entry.invoice_number),
        ("issue date", request.issue_date, entry.issue_date),
        ("orders", ", ".join(request.order_numbers), ", ".join(entry.order_numbers)),
    ):
        if ours != theirs:
            found.append(f"{name} {theirs} instead of {ours}")
    for name, ours, theirs in (
        ("total_net", request.total_net, entry.total_net),
        ("total_vat", request.total_vat, entry.total_vat),
        ("total_gross", request.total_gross, entry.total_gross),
    ):
        if ours != theirs:
            found.append(
                f"{name} {theirs.amount} {theirs.currency} instead of {ours.amount} {ours.currency}"
            )
    if entry.lines != request.lines:
        found.append("other lines than sent")
    return ", ".join(found)


def compare(request: PostingRequest, entries: Sequence[LedgerEntry]) -> tuple[str | None, str]:
    """For entries found under our reference: the entry number if it is exactly our posting,
    otherwise None and what a person has to look at.
    """
    numbers = ", ".join(entry.entry_id for entry in entries)
    if len(entries) > 1:
        return None, f"the ERP holds {len(entries)} entries with our reference: {numbers}"
    differs = differences(request, entries[0])
    if differs:
        return None, f"entry {numbers} has our reference and {differs}"
    return entries[0].entry_id, ""
