"""The arithmetic of a generated invoice."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from bap.contracts import Adjustment, AdjustmentKind, Field, InvoiceDoc, Number, VatRow

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Totals:
    nets: tuple[Decimal, ...]
    vat_table: tuple[tuple[Decimal, Decimal, Decimal], ...]  # rate, base, tax
    net: Decimal
    vat: Decimal
    gross: Decimal


def cents(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, ROUND_HALF_UP)


def num(value: Decimal) -> Field[Number]:
    return Field[Number](value=value)


def of(field: Field[Number]) -> Decimal:
    """The value of a field that every generated document states."""
    if field.value is None:
        raise ValueError("a generated document states this value")
    return field.value


def add_up(
    lines: Sequence[tuple[Decimal, Decimal, Decimal]],  # quantity, unit price, VAT rate
    adjustments: Sequence[tuple[AdjustmentKind, Decimal, Decimal]] = (),  # kind, amount, rate
    off: tuple[str, int, Decimal] | None = None,  # which equation, position, how much
) -> Totals:
    """Add up an invoice. ``off`` leaves exactly one equation short or over."""

    def shift(equation: str, position: int = 0) -> Decimal:
        if off is None or off[0] != equation or off[1] != position:
            return Decimal(0)
        return off[2]

    nets = tuple(cents(q * p) + shift("line", i) for i, (q, p, _) in enumerate(lines))
    bases: dict[Decimal, Decimal] = {}
    for net, (_, _, rate) in zip(nets, lines, strict=True):
        bases[rate] = bases.get(rate, Decimal(0)) + net
    for kind, amount, rate in adjustments:
        bases[rate] += amount if kind is AdjustmentKind.CHARGE else -amount
    table = tuple(
        (rate, base, cents(base * rate / 100) + shift("tax", i))
        for i, (rate, base) in enumerate(sorted(bases.items()))
    )
    net = sum(bases.values(), Decimal(0)) + shift("total_net")
    vat = sum((tax for _, _, tax in table), Decimal(0))
    return Totals(nets, table, net, vat, net + vat + shift("total_gross"))


def state(doc: InvoiceDoc, totals: Totals, adjustments: tuple[Adjustment, ...]) -> InvoiceDoc:
    """``doc`` with these amounts written on it."""
    return doc.model_copy(
        update={
            "lines": tuple(
                line.model_copy(update={"net": num(net)})
                for line, net in zip(doc.lines, totals.nets, strict=True)
            ),
            "adjustments": adjustments,
            "vat_table": tuple(
                VatRow(rate=num(rate), base=num(base), tax=num(tax))
                for rate, base, tax in totals.vat_table
            ),
            "total_net": num(totals.net),
            "total_vat": num(totals.vat),
            "total_gross": num(totals.gross),
        }
    )


def recompute(doc: InvoiceDoc, off: tuple[str, int, Decimal] | None = None) -> InvoiceDoc:
    """Every amount of ``doc`` again, from quantities, prices, rates and adjustments."""
    rates = [of(line.vat_rate) for line in doc.lines]
    # A charge or an allowance keeps a rate that some line still has.
    adjustments = tuple(
        a if of(a.vat_rate) in rates else a.model_copy(update={"vat_rate": num(rates[0])})
        for a in doc.adjustments
    )
    totals = add_up(
        [(of(x.quantity), of(x.unit_price), of(x.vat_rate)) for x in doc.lines],
        [(a.kind, of(a.amount), of(a.vat_rate)) for a in adjustments],
        off,
    )
    return state(doc, totals, adjustments)
