"""What the three searches take and return."""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import Field

from bap.contracts import LinkSource, Model, OrderLink


class Method(StrEnum):
    FUZZY = "fuzzy"
    SET_SEARCH = "set_search"
    AGENT = "agent"


class Delivery(Model):
    """What the invoice says about the delivery it bills. ``InvoiceDoc`` has no field for it."""

    dates: tuple[date, ...] = ()
    notes: tuple[str, ...] = ()
    """Delivery note numbers as printed."""


NO_DELIVERY = Delivery()


class Proposal(Model):
    order_numbers: tuple[str, ...] = ()
    """Empty when the method abstains."""
    evidence: tuple[str, ...] = ()
    """One line per order, or one line saying why none is proposed."""
    confidence: float = Field(default=0.0, ge=0, le=1)
    email: str | None = None
    """Draft to the supplier, from the agent only, when it proposes nothing."""
    method: Method
    cost: Decimal = Decimal(0)
    """US dollars."""
    latency: float = 0.0
    """Seconds."""
    turns: int = 0


def to_link(proposal: Proposal) -> OrderLink | None:
    if not proposal.order_numbers:
        return None
    # the contract knows no set search: it is matching without a model, like fuzzy
    source = LinkSource.AGENT if proposal.method is Method.AGENT else LinkSource.FUZZY
    reason = f"{proposal.method}: " + "; ".join(proposal.evidence)
    return OrderLink(order_numbers=proposal.order_numbers, source=source, reason=reason)
