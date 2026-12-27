"""The loss of approving an invoice, as ``docs/PREREGISTRATION.md`` section 3 defines it.

The only module of the pipeline and its evaluation that asks the oracle.
"""

from bap.contracts import CheckStatus, History, Model
from bap.foundry.oracle import oracle
from bap.match.normalise import reference
from bap.pipeline import Judgement
from bap.workflow.models import Values


class Scored(Model):
    vetoed: bool
    """A check failed, or a value that a posting needs is missing. Never approved alone."""
    score: int
    """Number of checks with the result ``missing``."""
    loss: bool
    loss_policy: bool
    loss_orders: bool
    loss_values: bool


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


def score(history: History, judgement: Judgement) -> Scored:
    failed = any(c.status is CheckStatus.FAILED for c in judgement.checks)
    policy = not oracle(history).should_approve
    orders = set(judgement.values.orders) != set(history.billed_orders)
    values = bool(differing_values(history, judgement.values))
    return Scored(
        vetoed=failed or bool(judgement.values.missing()),
        score=sum(c.status is CheckStatus.MISSING for c in judgement.checks),
        loss=policy or orders or values,
        loss_policy=policy,
        loss_orders=orders,
        loss_values=values,
    )
