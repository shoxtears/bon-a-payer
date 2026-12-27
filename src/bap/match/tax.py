"""R6: VAT and totals are right."""

from dataclasses import dataclass
from decimal import Decimal

from bap.contracts import AdjustmentKind, CatalogueEntry, CheckName, CheckResult

from .case import Case, Line, codes_for, only
from .findings import Findings
from .limits import EQUATION_TOLERANCE, round_cent
from .values import euros, plain, read_number


@dataclass(frozen=True)
class Extra:
    """A charge or an allowance, with the sign in the amount."""

    index: int
    amount: Decimal | None
    rate: Decimal | None


@dataclass(frozen=True)
class Row:
    index: int
    rate: Decimal | None
    base: Decimal | None
    tax: Decimal | None


def read_extras(case: Case) -> list[Extra]:
    extras: list[Extra] = []
    for index, adjustment in enumerate(case.doc.adjustments):
        amount = read_number(adjustment.amount)
        if amount is not None and adjustment.kind is AdjustmentKind.ALLOWANCE:
            amount = -amount
        extras.append(Extra(index, amount, read_number(adjustment.vat_rate)))
    return extras


def read_rows(case: Case) -> list[Row]:
    return [
        Row(i, read_number(row.rate), read_number(row.base), read_number(row.tax))
        for i, row in enumerate(case.doc.vat_table)
    ]


def _expect(found: Findings, what: str, stated: Decimal, computed: Decimal) -> None:
    """One equation of R6."""
    compared = f"{what}: stated {euros(stated)}, computed {euros(computed)}"
    if abs(stated - computed) <= EQUATION_TOLERANCE:
        found.hold(compared)
    else:
        found.fail(compared)


def _total(amounts: list[Decimal | None]) -> Decimal | None:
    """None as soon as one amount was not read."""
    read = [a for a in amounts if a is not None]
    return sum(read, Decimal(0)) if len(read) == len(amounts) else None


def _tax_on(base: Decimal, rate: Decimal) -> Decimal:
    return round_cent((base * rate).scaleb(-2))


def catalogue_entry(case: Case, line: Line) -> CatalogueEntry | None:
    """The entry for the article of the line that is valid on the issue date."""
    issued = case.doc.issue_date.value
    if case.supplier is None or issued is None:
        return None
    mine = [e for e in case.records.catalogue if e.supplier_id == case.supplier.supplier_id]
    article = line.code or case.article(line) or only(codes_for(line, mine))
    valid = [
        entry
        for entry in mine
        if entry.article.strip() == article
        and entry.valid_from <= issued
        and (entry.valid_to is None or issued <= entry.valid_to)
    ]
    return max(valid, key=lambda e: e.valid_from) if valid else None


def _check_line_rates(case: Case, found: Findings) -> None:
    found.look("issue_date")
    if case.doc.issue_date.value is None:
        found.miss("The issue date was not read, so no catalogue rate applies")
    if case.supplier is None:
        found.miss("No catalogue can be chosen, no supplier record was found")
    for line in case.lines:
        found.look(line.path("vat_rate"), line.path("article"))
        entry = catalogue_entry(case, line)
        if line.vat_rate is None:
            found.miss(f"{line.label}: the VAT rate was not read")
        elif entry is None:
            found.miss(f"{line.label}: no catalogue entry to compare the VAT rate with")
        else:
            compared = (
                f"{line.label}: VAT rate {plain(line.vat_rate)}%, "
                f"catalogue {plain(entry.vat_rate)}%"
            )
            if line.vat_rate == entry.vat_rate:
                found.hold(compared)
            else:
                found.fail(compared)


def _check_extra_rates(case: Case, extras: list[Extra], found: Findings) -> None:
    line_rates = {line.vat_rate for line in case.lines if line.vat_rate is not None}
    all_read = all(line.vat_rate is not None for line in case.lines)
    for extra in extras:
        found.look(f"adjustments.{extra.index}.vat_rate")
        if extra.rate is None:
            found.miss("The VAT rate of a charge or allowance was not read")
        elif extra.rate not in line_rates:
            note = f"Charge or allowance at {plain(extra.rate)}% VAT, a rate on no line"
            if all_read:
                found.fail(note)
            else:
                found.miss(note)


def _check_line_amounts(case: Case, found: Findings) -> None:
    for line in case.lines:
        found.look(line.path("quantity"), line.path("unit_price"), line.path("net"))
        q, price, net = line.quantity, line.unit_price, line.net
        if net is None or q is None:
            found.miss(f"{line.label}: the quantity or the net amount was not read")
        elif price is not None:
            _expect(found, f"{line.label} net amount", net, round_cent(q * price))
        elif q == 0:
            # no unit price can be derived, and none is needed
            _expect(found, f"{line.label} net amount", net, Decimal(0))


def _check_total_net(case: Case, extras: list[Extra], found: Findings) -> None:
    found.look("total_net")
    found.look(*(f"adjustments.{e.index}.amount" for e in extras))
    stated = read_number(case.doc.total_net)
    computed = _total([line.net for line in case.lines] + [e.amount for e in extras])
    if stated is None:
        found.miss("The total before VAT was not read")
    elif computed is None:
        found.miss("The total before VAT cannot be added up, an amount was not read")
    else:
        _expect(found, "Total before VAT", stated, computed)


def _base_from_document(case: Case, extras: list[Extra], rate: Decimal) -> Decimal | None:
    """Net amounts plus charges minus allowances at one rate."""
    rates = [line.vat_rate for line in case.lines] + [e.rate for e in extras]
    if any(r is None for r in rates):
        return None
    return _total(
        [line.net for line in case.lines if line.vat_rate == rate]
        + [e.amount for e in extras if e.rate == rate]
    )


def _check_vat_table(case: Case, extras: list[Extra], rows: list[Row], found: Findings) -> None:
    billed = {line.vat_rate for line in case.lines} | {extra.rate for extra in extras}
    for row in rows:
        found.look(*(f"vat_table.{row.index}.{name}" for name in ("rate", "base", "tax")))
        if row.rate is None or row.base is None or row.tax is None:
            found.miss("A value of the VAT table was not read")
        elif None not in billed and row.rate not in billed and (row.base or row.tax):
            # a cent of base at an invented rate can carry any amount of tax
            found.fail(f"The VAT table charges {plain(row.rate)}%, a rate on no line")
    for rate in dict.fromkeys(row.rate for row in rows if row.rate is not None):
        same = [row for row in rows if row.rate == rate]
        base = _total([row.base for row in same])
        tax = _total([row.tax for row in same])
        computed = _base_from_document(case, extras, rate)
        # an unread rate in the table may be a second row for this one
        if base is None or any(row.rate is None for row in rows):
            continue
        if computed is None:
            found.miss(f"The VAT base at {plain(rate)}% cannot be added up")
        else:
            _expect(found, f"VAT base at {plain(rate)}%", base, computed)
        if tax is not None:
            _expect(found, f"VAT at {plain(rate)}%", tax, _tax_on(base, rate))


def _bases(
    case: Case, extras: list[Extra], rows: list[Row]
) -> list[tuple[Decimal, Decimal]] | None:
    """Base per rate for the total VAT: the VAT table, or lines and extras if there is none."""
    pairs = (
        [(row.rate, row.base) for row in rows]
        if rows
        else [
            *((line.vat_rate, line.net) for line in case.lines),
            *((extra.rate, extra.amount) for extra in extras),
        ]
    )
    bases: dict[Decimal, Decimal] = {}
    for rate, base in pairs:
        if rate is None or base is None:
            return None
        bases[rate] = bases.get(rate, Decimal(0)) + base
    return list(bases.items())


def _check_total_vat(case: Case, extras: list[Extra], rows: list[Row], found: Findings) -> None:
    found.look("total_vat")
    stated = read_number(case.doc.total_vat)
    rates = (
        [line.vat_rate for line in case.lines]
        + [e.rate for e in extras]
        + [row.rate for row in rows]
    )
    bases = _bases(case, extras, rows)
    if stated is None:
        found.miss("The total VAT was not read")
    elif bases is None or any(rate is None for rate in rates):
        found.miss("The total VAT cannot be computed, a rate or a base was not read")
    else:
        computed = sum((_tax_on(base, rate) for rate, base in bases), Decimal(0))
        # an empty row of the VAT table must not widen the tolerance
        billed = {line.vat_rate for line in case.lines} | {extra.rate for extra in extras}
        tolerance = EQUATION_TOLERANCE * len(billed)
        compared = f"Total VAT: stated {euros(stated)}, computed {euros(computed)}"
        if abs(stated - computed) <= tolerance:
            found.hold(compared)
        else:
            found.fail(compared)


def _check_total_gross(case: Case, found: Findings) -> None:
    found.look("total_gross")
    net, vat, gross = (
        read_number(f) for f in (case.doc.total_net, case.doc.total_vat, case.doc.total_gross)
    )
    if net is None or vat is None or gross is None:
        found.miss("The total including VAT cannot be checked, a total was not read")
    else:
        _expect(found, "Total including VAT", gross, net + vat)


def check_tax(case: Case) -> CheckResult:
    found = Findings(CheckName.TAX)
    extras, rows = read_extras(case), read_rows(case)
    if not case.lines:
        # every sum starts from the lines, so only the last equation can be tried
        found.miss("No invoice line was read")
        _check_total_gross(case, found)
        return found.result("")
    _check_line_rates(case, found)
    _check_extra_rates(case, extras, found)
    _check_line_amounts(case, found)
    _check_total_net(case, extras, found)
    _check_vat_table(case, extras, rows, found)
    _check_total_vat(case, extras, rows, found)
    _check_total_gross(case, found)
    return found.result("VAT rates and totals are right")
