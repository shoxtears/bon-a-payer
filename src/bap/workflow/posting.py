"""What identifies a posting, what is sent, and what the ERP holds of it. No I/O."""

import base64
import hashlib
import json
from collections.abc import Sequence

from bap.contracts import (
    CheckResult,
    CheckStatus,
    Field,
    InvoiceDoc,
    InvoiceReading,
    Money,
    OrderLink,
    PostingRequest,
    Records,
    RegisteredInvoice,
)
from bap.erp_client import LedgerEntry
from bap.match.normalise import reference
from bap.workflow.allocate import allocate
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
    """The books with what we are posting added, except what the ERP already shows."""
    shown = {(i.supplier_id, reference(i.number), i.total_gross) for i in records.invoices}
    added = tuple(
        RegisteredInvoice(
            number=r.invoice_number,
            supplier_id=r.supplier_id,
            issue_date=r.issue_date,
            total_gross=r.total_gross.amount,
            lines=r.lines,
        )
        for r in ours
        if (r.supplier_id, reference(r.invoice_number), r.total_gross.amount) not in shown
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
    numbers = {order.number for order in billed}
    key = business_key(values)
    return PostingRequest(
        business_key=key,
        reference=reference_for(key),
        supplier_id=values.supplier_id,
        invoice_number=values.number,
        issue_date=values.issue_date,
        order_numbers=tuple(order.number for order in billed),
        lines=allocate(
            doc.lines,
            billed,
            [r for r in records.receipts if r.order_number in numbers],
            records.invoices,
        ),
        total_net=Money(amount=values.total_net, currency=values.currency),
        total_vat=Money(amount=values.total_vat, currency=values.currency),
        total_gross=Money(amount=values.total_gross, currency=values.currency),
    )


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
