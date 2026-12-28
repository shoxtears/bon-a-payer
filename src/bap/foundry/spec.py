"""The rates of a distribution of histories."""

from dataclasses import dataclass, replace
from decimal import Decimal

from bap.foundry.kinds import HeldOut, Problem
from bap.foundry.unseen import Unseen


@dataclass(frozen=True)
class Sizes:
    """How far outside its limit a problem goes: just outside, or clearly wrong."""

    near: tuple[Decimal, Decimal]
    far: tuple[Decimal, Decimal]


NEAR_LIMIT_SHARE = 0.3  # of the problems with a size

# Billed price over the agreed one, as a share of it. The limit is 0.02.
PRICE_EXCESS = Sizes((Decimal("0.02"), Decimal("0.04")), (Decimal("0.04"), Decimal("0.30")))
# Charges above the 25.00 EUR limit, in EUR.
CHARGE_EXCESS = Sizes((Decimal("0.01"), Decimal("1.00")), (Decimal("1.00"), Decimal("200.00")))
# Quantity beyond what may be billed, as a share of the accepted quantity (measured goods).
QUANTITY_EXCESS = Sizes((Decimal("0.0005"), Decimal("0.01")), (Decimal("0.01"), Decimal("0.50")))
# The same for goods counted by the piece, in pieces.
PIECE_EXCESS = Sizes((Decimal(1), Decimal(1)), (Decimal(2), Decimal(40)))
# How far one equation is off, in EUR. The limit is 0.01.
TOTALS_OFF = Sizes((Decimal("0.02"), Decimal("0.02")), (Decimal("0.03"), Decimal("500.00")))
# Shifted prices: how much a supplier raised them.
PRICE_RAISE = (Decimal("0.03"), Decimal("0.15"))


@dataclass(frozen=True)
class Spec:
    """Probabilities per history. The defaults are the main distribution."""

    # File formats; they add up to 1.
    format_facturx: float = 0.40
    format_ubl: float = 0.10
    format_pdf: float = 0.30
    format_scan: float = 0.20
    # Drawn uniformly for files with a page. S01 to S05 are kept for shifted distributions.
    layouts: tuple[str, ...] = tuple(f"L{i:02d}" for i in range(1, 12))
    eu_supplier: float = 0.06

    problem_rate: float = 0.20
    problems: tuple[Problem | HeldOut | Unseen, ...] = tuple(Problem)  # equal weight
    # The problem of seed i is ``problems[i % len(problems)]``, not drawn.
    in_turn: bool = False
    # Clean invoices are worded unusually.
    unusual_wording: bool = False
    # Share of otherwise clean invoices on which the supplier raised some prices.
    price_raise: float = 0.0

    # Values that a document does not state.
    absent_bank_account: float = 0.12
    absent_supplier_ids: float = 0.05
    absent_order_number: float = 0.08
    absent_article_codes: float = 0.08  # from the page only
    mistyped_order_number: float = 0.03

    # Harmless oddities, drawn independently. One that needs a value the document
    # does not state is dropped.
    rounding_cent: float = 0.10
    bank_change: float = 0.05
    partial_delivery: float = 0.25
    unusual_vat: float = 0.15  # includes the reverse charge of EU suppliers
    extra_charge: float = 0.10
    allowance: float = 0.05
    trading_name: float = 0.03
    call_off: float = 0.08
    price_above: float = 0.10
    price_below: float = 0.05
    several_orders: float = 0.08
    over_ordered: float = 0.02
    over_receipt: float = 0.03
    second_delivery: float = 0.02
    several_accounts: float = 0.03


MAIN = Spec()


def forced(spec: Spec, kind: Problem | HeldOut | Unseen | None) -> Spec:
    """``spec`` with every history carrying ``kind``, or none carrying a problem."""
    if kind is None:
        return replace(spec, problem_rate=0.0)
    return replace(spec, problem_rate=1.0, problems=(kind,))


CLEAN = forced(MAIN, None)
SHIFT_LAYOUTS = replace(MAIN, layouts=tuple(f"S{i:02d}" for i in range(1, 6)))
SHIFT_PRICES = replace(MAIN, price_raise=0.4)
SHIFT_HELDOUT = replace(MAIN, problems=tuple(HeldOut))
UNSEEN_KINDS = replace(MAIN, problem_rate=1.0, problems=tuple(Unseen), in_turn=True)
UNUSUAL_WORDING = replace(CLEAN, unusual_wording=True, extra_charge=0.5)
