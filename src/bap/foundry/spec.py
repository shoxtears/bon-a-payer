"""The rates of a distribution of histories."""

from dataclasses import dataclass

from bap.foundry.kinds import Problem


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
    problems: tuple[Problem, ...] = tuple(Problem)  # equal weight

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
