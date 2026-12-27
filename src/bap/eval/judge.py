"""The loss of approving an invoice, as ``docs/PREREGISTRATION.md`` section 3 defines it.

The only module of the pipeline and its evaluation that asks the oracle.
"""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from decimal import Decimal

from bap.contracts import CheckStatus, History, InvoiceDoc, Model, PostingRequest
from bap.foundry.oracle import oracle, quantities_of
from bap.match.normalise import reference
from bap.pipeline import Judgement
from bap.workflow.models import Values


class Scored(Model):
    vetoed: bool
    """``Judgement.held``: held at every threshold."""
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


def differing_values(history: History, values: Values) -> list[str]:
    """The values that would be posted and are not what the document says. The order number
    conventions of the policy apply to the invoice number.
    """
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
    values = bool(differing_values(history, judgement.values))
    booking = request is not None and booked_wrongly(history, request)
    return Scored(
        vetoed=judgement.held,
        score=sum(c.status is CheckStatus.MISSING for c in judgement.checks),
        loss=policy or orders or values or booking,
        loss_policy=policy,
        loss_orders=orders,
        loss_values=values,
        loss_booking=booking,
    )
