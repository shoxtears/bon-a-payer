"""What identifies a posting, what is sent, and what the ERP holds of it. No I/O."""

import base64
import hashlib
import json
from collections.abc import Sequence

from bap.contracts import InvoiceDoc, Money, OrderLink, PostingRequest, Records
from bap.erp_client import LedgerEntry
from bap.workflow.allocate import allocate
from bap.workflow.models import Values


def normalised(number: str) -> str:
    return "".join(c for c in number.upper() if c.isalnum())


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


def business_key(values: Values) -> str:
    """Supplier, normalised number, currency and total. The values must be complete."""
    assert values.number is not None
    assert values.total_gross is not None
    total = format(values.total_gross.normalize(), "f")
    return f"{values.supplier_id}|{normalised(values.number)}|{values.currency}|{total}"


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
    """The values must be complete. ``records`` are those of the supplier."""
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
    named = {normalised(number) for number in stated if number}
    if link is not None:
        named |= {normalised(number) for number in link.order_numbers}
    billed = sorted(
        (order for order in records.orders if normalised(order.number) in named),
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


def compare(request: PostingRequest, entries: Sequence[LedgerEntry]) -> tuple[str | None, str]:
    """For entries found under our reference: the entry number if it is exactly our posting,
    otherwise None and what a person has to look at.
    """
    numbers = ", ".join(entry.entry_id for entry in entries)
    if len(entries) > 1:
        return None, f"the ERP holds {len(entries)} entries with our reference: {numbers}"
    entry = entries[0]
    ours = (request.supplier_id, request.total_net, request.total_vat, request.total_gross)
    theirs = (entry.supplier_id, entry.total_net, entry.total_vat, entry.total_gross)
    if ours != theirs:
        return None, f"entry {numbers} has our reference and another supplier or other amounts"
    return entry.entry_id, ""
