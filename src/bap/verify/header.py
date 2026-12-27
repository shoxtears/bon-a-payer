"""Everything outside the line table: the head, the parties, the totals and the VAT table."""

import re
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from rapidfuzz.distance import Levenshtein
from schwifty import IBAN

from bap.contracts import Company, Field, FieldBinding, InvoiceDoc, PartyFields, Records
from bap.extract import convert
from bap.extract.evidence import Match, squeezed
from bap.match import normalise
from bap.verify.page import (
    NUMBER,
    Label,
    Sheet,
    amount,
    conflict,
    day,
    not_found,
    ok,
    starts_with,
    wrong,
)
from bap.verify.table import Table

_CENT = Decimal("0.01")
_REFERENCE = re.compile(r"(?:[A-Z]{1,4} )?(?=[\w/.-]*\d)[\w/.-]*\w(?: \d+)*")
_IDENTIFIERS = {
    "siren": re.compile(r"\d{3} ?\d{3} ?\d{3}(?![ ]?\d)"),
    "siret": re.compile(r"\d{3} ?\d{3} ?\d{3} ?\d{5}"),
    "vat_id": re.compile(r"[A-Z]{2} ?[0-9A-Z]{2} ?\d[\d ]{6,12}\d"),
}
_IBAN = re.compile(r"[A-Z]{2}\d{2}(?: ?[0-9A-Z]{1,4}){3,8}")
_CURRENCY = re.compile(r"€|\$|£|\b(?:EUR|USD|GBP|CHF|euros?)\b", re.IGNORECASE)
_VAT_ROW = re.compile(
    rf"(?i)({NUMBER})\s?%\s*/?\s*({NUMBER})\s?(?:€|EUR)?\s+/?\s*({NUMBER})(?![\d%])"
)
_FACTOR = re.compile(r"(?i)cr[ée]ance\s+c[ée]d[ée]e|\bfactor\b|subrogat")
# Labels whose values are never what a field of the head stands for.
_OTHERS = ("due", "delivery_note", "delivery_date", "order_date", "customer")


def _join(sheet: Sheet, labels: Sequence[Label]) -> list[str]:
    return [t for c in labels for t in (sheet.beside(c), sheet.below(c)) if t]


def _decide[T](
    path: str,
    value: T,
    own: Collection[T],
    foreign: Collection[T],
    *,
    confirmed: str,
    on_page: bool,
) -> FieldBinding:
    if value in own:
        return ok(path, "at its own label")
    if own:
        shown = ", ".join(map(str, own))
        if confirmed:
            return conflict(path, f"{confirmed}, but its label shows {shown}")
        return wrong(path, f"its label shows {shown}")
    if value in foreign:
        return wrong(path, "stands at the label of another field")
    if confirmed:
        return ok(path, confirmed)
    if not on_page:
        return not_found(path, "not on the page as read")
    return not_found(path, "no label of this field beside it")


def _reference_at(text: str) -> str | None:
    found = _REFERENCE.match(text)
    return found[0] if found else None


def _number(sheet: Sheet, page: InvoiceDoc, xml: InvoiceDoc | None) -> Iterator[FieldBinding]:
    labels = sheet.of("number")
    value = page.number.value
    shown = sheet.at(labels, _reference_at)
    if value is None:
        if shown:
            yield not_found("number", f"its label shows {shown[0]}")
        return
    # The label decides, so compare the whole slot: a reading may have cut or added characters.
    at_own = any(starts_with(text, value) for text in _join(sheet, labels))
    foreign = sheet.of("order", *_OTHERS)
    yield _decide(
        "number",
        value,
        [value] if at_own else shown,
        [value] if any(starts_with(t, value) for t in _join(sheet, foreign)) else [],
        confirmed="equals the XML" if xml and xml.number.value == value else "",
        on_page=bool(sheet.words.find(value)),
    )


def _issue_date(sheet: Sheet, page: InvoiceDoc, xml: InvoiceDoc | None) -> Iterator[FieldBinding]:
    value = page.issue_date.value
    own = sheet.at(sheet.of("issue"), day)
    if value is None:
        if own:
            yield not_found("issue_date", f"its label shows {own[0]}")
        return
    yield _decide(
        "issue_date",
        value,
        own,
        sheet.at(sheet.of(*_OTHERS), day),
        confirmed="equals the XML" if xml and xml.issue_date.value == value else "",
        on_page=value in sheet.days(),
    )


def _currency(sheet: Sheet, page: InvoiceDoc) -> Iterator[FieldBinding]:
    printed = {
        convert.currency(m[0]) or "" for line in sheet.lines for m in _CURRENCY.finditer(line.text)
    }
    value = page.currency.value
    if value is None:
        if printed:
            yield not_found("currency", "the page names a currency")
    elif value in printed:
        yield ok("currency", "printed on the page")
    elif printed:
        yield wrong("currency", f"the page names {', '.join(sorted(printed))}")
    else:
        yield not_found("currency", "the page names no currency")


@dataclass(frozen=True)
class _Areas:
    """Which lines and left edges belong to the address of the buyer and of the delivery."""

    buyer: frozenset[tuple[int, float]]
    delivery: frozenset[tuple[int, float]]
    factoring: frozenset[int]

    def of(self, line: int, x0: float) -> str:
        for name, area in (("buyer", self.buyer), ("delivery", self.delivery)):
            if any(i == line and x - 8 <= x0 < x + 120 for i, x in area):
                return name
        return "factoring" if line in self.factoring else "supplier"


def _block(sheet: Sheet, kind: str) -> frozenset[tuple[int, float]]:
    """The lines under "Facturé à" and the like that start where it does."""
    found: set[tuple[int, float]] = set()
    for label in sheet.of(kind):
        head = sheet.lines[label.line]
        last = head.y0
        found.add((label.line, label.x0))
        for i in range(label.line + 1, len(sheet.lines)):
            line = sheet.lines[i]
            if i in sheet.table_lines or line.page != head.page:
                break
            if line.y0 - last > 2.5 * head.height:
                break
            if any(abs(s.x0 - label.x0) < 8 for s in line.segments()):
                found.add((i, label.x0))
                last = line.y0
    return frozenset(found)


def _areas(sheet: Sheet) -> _Areas:
    factoring = {i for i, line in enumerate(sheet.lines) if _FACTOR.search(line.text)}
    return _Areas(_block(sheet, "billed_to"), _block(sheet, "delivered_to"), frozenset(factoring))


def _printed_identifiers(sheet: Sheet, areas: _Areas, kind: str) -> list[tuple[str, str]]:
    """Area and value of every identifier that follows its label."""
    found: list[tuple[str, str]] = []
    for label in sheet.of(kind):
        if match := _IDENTIFIERS[kind].match(sheet.beside(label) or sheet.below(label)):
            found.append((areas.of(label.line, label.x0), squeezed(match[0])))
    return found


def _record_values(companies: Sequence[Company], kind: str) -> set[str]:
    values = (c.siren if kind == "siret" else getattr(c, kind) for c in companies)
    return {normalise.identifier(v) for v in values if v}


def _identifiers(
    sheet: Sheet,
    areas: _Areas,
    who: str,
    party: PartyFields,
    other: PartyFields | None,
    records: Records,
) -> Iterator[FieldBinding]:
    suppliers = [s.company for s in records.suppliers]
    ours, theirs = (
        (suppliers, [records.buyer]) if who == "supplier" else ([records.buyer], suppliers)
    )
    mine = ("supplier", "factoring") if who == "supplier" else ("buyer",)
    for kind in _IDENTIFIERS:
        path = f"{who}.{kind}"
        printed = _printed_identifiers(sheet, areas, kind)
        own = [value for area, value in printed if area in mine]
        value: str | None = getattr(party, kind).value
        if value is None:
            if own:
                yield not_found(path, f"the page shows {own[0]}")
            continue
        value = normalise.identifier(value)
        known = _record_values(ours, kind)
        key = value[:9] if kind == "siret" else value
        confirmed = ""
        if other and getattr(other, kind).value == value:
            confirmed = "equals the XML"
        elif key in known:
            confirmed = "equals the records"
        near = sheet.scanned and any(0 < Levenshtein.distance(key, k) <= 2 for k in known)
        elsewhere = [v for area, v in printed if area not in mine]
        for label in (k for k in _IDENTIFIERS if k != kind):
            elsewhere += [v for _, v in _printed_identifiers(sheet, areas, label)]
        if value in own:
            # A scan can lose a digit: a number that almost matches the records was misread.
            if near and not confirmed:
                yield not_found(path, "differs from the records by one or two characters")
            else:
                yield ok(path, "at its own label")
        elif value in elsewhere:
            yield wrong(path, "stands at the label of another party or identifier")
        elif own:
            if confirmed:
                yield conflict(path, f"{confirmed}, but the page shows {own[0]}")
            else:
                yield wrong(path, f"its label shows {own[0]}")
        elif key in _record_values(theirs, kind):
            yield wrong(path, "belongs to the other party")
        elif confirmed:
            yield ok(path, confirmed)
        else:
            yield not_found(path, "no label of this identifier beside it")


def _whole(sheet: Sheet, match: Match) -> tuple[bool, int, float]:
    """Whether a match is a name of its own on its line, and where it starts."""
    for i, line in enumerate(sheet.lines):
        if line.page != match.page:
            continue
        for segment in line.segments():
            for word in segment.words:
                if abs(word.x0 - match.x0) > 0.5 or abs(word.y0 - match.y0) > 0.5:
                    continue
                at = segment.text.find(match.text)
                if at < 0:
                    return True, i, word.x0
                before = segment.text[:at].rstrip()
                after = segment.text[at + len(match.text) :].lstrip()
                alone = (not before or before.endswith((":", ",", "-"))) and (
                    not after or after[0] in ",.;(-"
                )
                return alone, i, word.x0
    return True, 0, match.x0


def _name(
    sheet: Sheet, areas: _Areas, who: str, name: str, other: str | None, records: Records
) -> FieldBinding:
    path = f"{who}.name"
    matches = sheet.words.find(name)
    companies = [s.company for s in records.suppliers] if who == "supplier" else [records.buyer]
    known = {normalise.company_name(c.name) for c in companies}
    read = normalise.company_name(name)
    confirmed = "equals the XML" if other == name else ""
    if read in known:
        confirmed = confirmed or "equals the records"
    if not matches:
        return ok(path, confirmed) if confirmed else not_found(path, "not on the page as read")
    if all(" ".join(m.text.split()) != name for m in matches):
        return not_found(path, f"the page prints {matches[0].text}")
    mine = ("supplier",) if who == "supplier" else ("buyer", "delivery")
    wholes = (_whole(sheet, m) for m in matches)
    places = [(alone, areas.of(line, x0)) for alone, line, x0 in wholes]
    if not any(alone for alone, _ in places):
        return wrong(path, "only part of a longer name on the page")
    at_party = any(alone and area in mine for alone, area in places)
    if not at_party and (who == "supplier" or not confirmed):
        return wrong(path, "stands only where another party is named")
    if not confirmed and sheet.scanned:
        near = squeezed(read)
        if any(0 < Levenshtein.distance(near, squeezed(k)) <= 2 for k in known):
            return not_found(path, "differs from the records by one or two characters")
    return ok(path, confirmed or "a name of its own where this party is named")


def _totals(sheet: Sheet, page: InvoiceDoc, xml: InvoiceDoc | None) -> Iterator[FieldBinding]:
    net, tax, gross = page.total_net.value, page.total_vat.value, page.total_gross.value
    lines = sum((line.net.value or Decimal(0) for line in page.lines), Decimal(0))
    for a in page.adjustments:
        signed = a.amount.value or Decimal(0)
        lines += signed if a.kind == "charge" else -signed
    rows = [r.tax.value for r in page.vat_table if r.tax.value is not None]
    both = net is not None and tax is not None and gross is not None and net + tax == gross
    equations = {
        "total_net": net is not None and (net == lines or both),
        "total_vat": tax is not None and (tax == sum(rows, Decimal(0)) or both),
        "total_gross": both,
    }
    kinds = {"total_net": "net", "total_vat": "vat", "total_gross": "gross"}
    printed = sheet.amounts()
    for path, kind in kinds.items():
        value: Decimal | None = getattr(page, path).value
        own = sheet.at(sheet.of(kind), amount)
        if value is None:
            if own:
                yield not_found(path, f"its label shows {own[0]}")
            continue
        confirmed = ""
        if xml and getattr(xml, path).value == value:
            confirmed = "equals the XML"
        elif equations[path] and not own:
            confirmed = "the totals add up"
        others = [k for k in kinds.values() if k != kind]
        yield _decide(
            path,
            abs(value),
            own,
            sheet.at(sheet.of(*others), amount),
            confirmed=confirmed,
            on_page=abs(value) in printed,
        )


def _adjustments(sheet: Sheet, page: InvoiceDoc, xml: InvoiceDoc | None) -> Iterator[FieldBinding]:
    printed: list[tuple[str, Decimal, Decimal | None]] = []
    for label in sheet.of("charge", "allowance"):
        values = sheet.at([label], amount)
        rate = re.search(rf"TVA\s+({NUMBER})\s?%", sheet.lines[label.line].text[label.end :][:20])
        if values:
            printed.append((label.kind, values[0], convert.number(rate[1]) if rate else None))
    left = list(printed)
    for i, adjustment in enumerate(page.adjustments):
        prefix, value = f"adjustments.{i}", adjustment.amount.value
        found = next((p for p in left if p[1] == value), None)
        if found:
            left.remove(found)
        other = xml.adjustments[i] if xml and i < len(xml.adjustments) else None
        in_xml = bool(other and other.amount.value == value and other.kind == adjustment.kind)
        if value is not None:
            yield (
                ok(f"{prefix}.amount", "at its own label")
                if found
                else ok(f"{prefix}.amount", "equals the XML")
                if in_xml
                else not_found(f"{prefix}.amount", "no freight or discount label shows it")
            )
        if found and found[0] != adjustment.kind:
            yield wrong(f"{prefix}.kind", f"the label names a {found[0]}")
        elif found or in_xml:
            yield ok(f"{prefix}.kind", "named by its label")
        else:
            yield not_found(f"{prefix}.kind", "no label of an adjustment shows it")
        if (rate := adjustment.vat_rate.value) is not None:
            at_label = found[2] if found else None
            yield (
                wrong(f"{prefix}.vat_rate", f"its label names {at_label} %")
                if at_label is not None and at_label != rate
                else ok(f"{prefix}.vat_rate", "printed")
                if rate in sheet.amounts()
                else not_found(f"{prefix}.vat_rate", "not on the page as read")
            )
        if adjustment.label.value is not None:
            yield ok(f"{prefix}.label", "not judged")
    for position, (_, value, _) in enumerate(left):
        path = f"adjustments.{len(page.adjustments) + position}.amount"
        yield not_found(path, f"the page shows {value}, which was not read")


def _vat_rows(sheet: Sheet) -> list[tuple[Decimal, Decimal, Decimal]]:
    rows: list[tuple[Decimal, Decimal, Decimal]] = []
    for i, line in enumerate(sheet.lines):
        if i in sheet.table_lines:
            continue
        for match in _VAT_ROW.finditer(line.text):
            rate, base, tax = (convert.number(part) for part in match.groups())
            if rate is not None and base is not None and tax is not None:
                rows.append((rate, base, tax))
    return rows


def _vat_table(sheet: Sheet, page: InvoiceDoc, xml: InvoiceDoc | None) -> Iterator[FieldBinding]:
    printed = _vat_rows(sheet)
    left = list(printed)
    amounts = sheet.amounts()
    for i, row in enumerate(page.vat_table):
        read = (row.rate.value, row.base.value, row.tax.value)
        shared = [sum(a == b for a, b in zip(p, read, strict=True)) for p in left]
        near = left[shared.index(max(shared))] if any(shared) else None
        if near:
            left.remove(near)
        other = xml.vat_table[i] if xml and i < len(xml.vat_table) else None
        rate, base, tax = read
        adds = (
            rate is not None
            and base is not None
            and tax is not None
            and abs((base * rate / 100).quantize(_CENT, ROUND_HALF_UP) - tax) <= _CENT
        )
        for j, key in enumerate(("rate", "base", "tax")):
            path, value = f"vat_table.{i}.{key}", read[j]
            if value is None:
                if near:
                    yield not_found(path, f"the row shows {near[j]}")
                continue
            confirmed = ""
            if other and getattr(other, key).value == value:
                confirmed = "equals the XML"
            if near and near[j] == value:
                yield ok(path, "in the VAT table")
            elif near:
                yield wrong(path, f"the row shows {near[j]}")
            elif confirmed or (adds and value in amounts):
                yield ok(path, confirmed or "base times rate gives the tax")
            else:
                yield not_found(path, "no such row in a VAT table")
    for position, _ in enumerate(left):
        path = f"vat_table.{len(page.vat_table) + position}.rate"
        yield not_found(path, "a row of the VAT table was not read")


def _order_references(
    sheet: Sheet,
    table: Table,
    page: InvoiceDoc,
    xml: InvoiceDoc | None,
    records: Records,
) -> Iterator[FieldBinding]:
    slots = _join(sheet, sheet.of("order"))
    column = [r.cells["order_reference"] for r in table.rows if "order_reference" in r.cells]
    foreign = _join(sheet, sheet.of("number", *_OTHERS))
    on_books = {normalise.reference(o.number) for o in records.orders}
    in_xml = {f.value for f in xml.order_references} if xml else set[str | None]()
    read: set[str] = set()
    for i, reference in enumerate(page.order_references):
        value = reference.value
        if value is None:
            continue
        path, key = f"order_references.{i}", normalise.reference(value)
        read.add(key)
        listed = (part.strip() for slot in slots for part in slot.split(","))
        if any(starts_with(t, value) for t in (*listed, *slots, *column)):
            yield ok(path, "at an order label or in the order column")
        elif any(starts_with(t, value) for t in foreign):
            yield wrong(path, "stands at the label of another field")
        elif value in in_xml:
            yield ok(path, "equals the XML")
        elif key in on_books and sheet.words.find(value):
            yield ok(path, "an order on the books")
        else:
            yield not_found(path, "no order label beside it")
    shown: list[str] = []
    for label in sheet.of("order"):
        slot = sheet.beside(label) or sheet.below(label)
        shown += [m[0] for part in slot.split(",") if (m := _REFERENCE.match(part.strip()))]
    missed = dict.fromkeys(v for v in (*shown, *column) if normalise.reference(v) not in read)
    for position, value in enumerate(missed):
        path = f"order_references.{len(page.order_references) + position}"
        yield not_found(path, f"the page shows {value}, which was not read")


def _ibans(
    sheet: Sheet, page: InvoiceDoc, xml: InvoiceDoc | None, records: Records
) -> Iterator[FieldBinding]:
    printed = [squeezed(m[0]) for c in sheet.of("iban") if (m := _IBAN.match(sheet.beside(c)))]
    known = {normalise.identifier(a.iban) for s in records.suppliers for a in s.accounts}
    in_xml = {normalise.identifier(f.value) for f in xml.ibans if f.value} if xml else set[str]()
    read: set[str] = set()
    for i, account in enumerate(page.ibans):
        if account.value is None:
            continue
        path, value = f"ibans.{i}", normalise.identifier(account.value)
        read.add(value)
        at_label = any(p.startswith(value) for p in printed)
        if sheet.scanned and value not in known and not IBAN(value, allow_invalid=True).is_valid:
            yield not_found(path, "its check digits are wrong, so the scan was misread")
        elif at_label:
            yield ok(path, "after the word IBAN")
        elif value in known or value in in_xml:
            yield ok(path, "an account on the books or in the XML")
        else:
            yield not_found(path, "no IBAN label beside it")
    missed = [p for p in printed if not any(p.startswith(v) for v in read)]
    if sheet.of("iban") and not read and not missed:
        missed = [""]
    for position, _ in enumerate(missed):
        yield not_found(f"ibans.{len(page.ibans) + position}", "an IBAN on the page was not read")


def _value(field: Field[str] | Field[date]) -> str | None:
    return None if field.value is None else str(field.value)


def header_bindings(
    sheet: Sheet,
    table: Table,
    page: InvoiceDoc,
    xml: InvoiceDoc | None,
    records: Records,
) -> Iterator[FieldBinding]:
    yield from _number(sheet, page, xml)
    yield from _issue_date(sheet, page, xml)
    yield from _currency(sheet, page)
    areas = _areas(sheet)
    for who, party, other in (
        ("supplier", page.supplier, xml.supplier if xml else None),
        ("buyer", page.buyer, xml.buyer if xml else None),
    ):
        if (name := party.name.value) is not None:
            yield _name(sheet, areas, who, name, _value(other.name) if other else None, records)
        yield from _identifiers(sheet, areas, who, party, other, records)
    yield from _totals(sheet, page, xml)
    yield from _adjustments(sheet, page, xml)
    yield from _vat_table(sheet, page, xml)
    yield from _order_references(sheet, table, page, xml, records)
    yield from _ibans(sheet, page, xml, records)
