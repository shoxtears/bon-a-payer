"""The loss of approving an invoice, as ``docs/PREREGISTRATION.md`` section 3 defines it.

The only module of the pipeline and its evaluation that asks the oracle.
"""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from decimal import Decimal

from bap.contracts import History, InvoiceDoc, Model, PostingRequest
from bap.foundry.oracle import oracle, quantities_of
from bap.match.normalise import reference
from bap.pipeline import Judgement, approves
from bap.risk.calibrate import THRESHOLDS
from bap.risk.decide import decide
from bap.workflow.models import Values


class Scored(Model):
    approved: tuple[int, ...]
    """The thresholds at which ``pipeline.approves`` posts it without a person."""
    vetoed: bool
    """No threshold does."""
    score: int
    """Number of checks with the result ``missing``."""
    loss: bool
    loss_policy: bool
    loss_orders: bool
    loss_values: bool
    loss_booking: bool
    """The request books another quantity of an article at a unit price than the document bills,
    or books on an order that is not a true one.
    """


def broken_rules(history: History) -> tuple[str, ...]:
    """Why the policy holds the invoice."""
    return oracle(history).broken_rules


def _header(judgement: Judgement) -> Values:
    """The header of the request. Without a request, what was found of it."""
    request = judgement.request
    if request is None:
        return judgement.values
    return Values(
        supplier_id=request.supplier_id,
        number=request.invoice_number,
        issue_date=request.issue_date,
        currency=request.total_gross.currency,
        total_net=request.total_net.amount,
        total_vat=request.total_vat.amount,
        total_gross=request.total_gross.amount,
    )


def differing_values(history: History, judgement: Judgement) -> list[str]:
    """What would be posted and is not what the document says. The order number conventions of
    the policy apply to the invoice number.
    """
    values = _header(judgement)
    doc = history.xml or history.page
    assert doc is not None

    def normal(number: str | None) -> str | None:
        return None if number is None else reference(number)

    pairs: tuple[tuple[str, object, object], ...] = (
        ("supplier_id", values.supplier_id, history.records.suppliers[0].supplier_id),
        ("number", normal(values.number), normal(doc.number.value)),
        ("issue_date", values.issue_date, doc.issue_date.value),
        ("currency", values.currency, doc.currency.value),
        ("total_net", values.total_net, doc.total_net.value),
        ("total_vat", values.total_vat, doc.total_vat.value),
        ("total_gross", values.total_gross, doc.total_gross.value),
    )
    return [name for name, posted, stated in pairs if posted != stated]


# An article and a unit price. Decimals are equal by value: 1.50 is 1.5.
type _Billed = tuple[str, Decimal | None]


def _totals(rows: Iterable[tuple[str, Decimal | None, Decimal]]) -> dict[_Billed, Decimal]:
    total: defaultdict[_Billed, Decimal] = defaultdict(Decimal)
    for article, price, quantity in rows:
        total[article.strip(), price] += quantity
    return {billed: quantity for billed, quantity in total.items() if quantity}


def _lines_of(history: History, doc: InvoiceDoc) -> Iterator[tuple[str, Decimal | None, Decimal]]:
    """Article, unit price and quantity of every line that states a quantity."""
    for line in doc.lines:
        price = line.unit_price.value
        if price is None and line.net.value is not None and line.quantity.value:
            price = line.net.value / line.quantity.value
        # one line at a time: the oracle names its article
        alone = quantities_of(history, doc.model_copy(update={"lines": (line,)}))
        for article, quantity in alone.items():
            yield article, price, quantity


def booked_wrongly(history: History, request: PostingRequest) -> bool:
    """Compared with the document as it truly reads, with the oracle's naming of an article and
    nothing of the code that booked.
    """
    doc = history.xml or history.page
    assert doc is not None
    booked = _totals((row.article, row.unit_price, row.quantity) for row in request.lines)
    elsewhere = any(row.order_number not in history.billed_orders for row in request.lines)
    return booked != _totals(_lines_of(history, doc)) or elsewhere


def score(history: History, judgement: Judgement) -> Scored:
    policy = not oracle(history).should_approve
    request = judgement.request
    posted = set(request.order_numbers) if request else set[str]()
    orders = posted != set(history.billed_orders)
    values = bool(differing_values(history, judgement))
    booking = request is not None and booked_wrongly(history, request)
    approved = tuple(t for t in THRESHOLDS if approves(judgement, t))
    return Scored(
        approved=approved,
        vetoed=not approved,
        score=decide(judgement.checks, None, None).score,
        loss=policy or orders or values or booking,
        loss_policy=policy,
        loss_orders=orders,
        loss_values=values,
        loss_booking=booking,
    )
