"""Everything outside the line table and the addresses: head, totals, VAT table, lists."""

import re
from collections.abc import Callable, Iterator, Sequence
from decimal import ROUND_HALF_UP, Decimal

from rapidfuzz.distance import Levenshtein
from schwifty import IBAN

from bap.contracts import FieldBinding, InvoiceDoc, Records
from bap.extract import convert
from bap.extract.evidence import CHARACTERS_PER_ERROR, squeezed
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
from bap.verify.parties import party_bindings
from bap.verify.table import Table

_CENT = Decimal("0.01")
_REFERENCE = re.compile(r"(?:[A-Z]{1,4} )?(?=[\w/.-]*\d)[\w/.-]*\w(?: \d+)*")
_IBAN = re.compile(r"[A-Z]{2}\d{2}(?: ?[0-9A-Z]{1,4}){3,8}")
_CURRENCY = re.compile(r"€|\$|£|\b(?:EUR|USD|GBP|CHF|euros?)\b", re.IGNORECASE)
_VAT_ROW = re.compile(
    rf"(?i)({NUMBER})\s?%\s*/?\s*({NUMBER})\s?(?:€|EUR)?\s+/?\s*({NUMBER})(?![\d%])"
)
# A shorter number beside the word "Commande" is the house number of an address.
_SHORTEST_REFERENCE = 4
# Labels whose values are never what a field of the head stands for.
_OTHERS = ("due", "delivery_note", "delivery_date", "order_date", "customer")


def _join(sheet: Sheet, labels: Sequence[Label]) -> list[str]:
    return [t for c in labels for t in (sheet.beside(c), sheet.below(c)) if t]


def _reference_at(text: str) -> str | None:
    found = _REFERENCE.match(text)
    return found[0] if found else None


def _equations(page: InvoiceDoc) -> set[str]:
    """The totals that an equation confirms."""
    net, tax, gross = page.total_net.value, page.total_vat.value, page.total_gross.value
    lines = sum((line.net.value or Decimal(0) for line in page.lines), Decimal(0))
    for a in page.adjustments:
        signed = a.amount.value or Decimal(0)
        lines += signed if a.kind == "charge" else -signed
    rows = sum((r.tax.value or Decimal(0) for r in page.vat_table), Decimal(0))
    both = net is not None and tax is not None and gross is not None and net + tax == gross
    holds = {"total_net": net == lines or both, "total_vat": tax == rows or both}
    return {path for path, held in (holds | {"total_gross": both}).items() if held}


# The labels of each value of the head, and those that would name it something else.
_LABELLED: dict[str, tuple[str, tuple[str, ...]]] = {
    "number": ("number", ("order", *_OTHERS)),
    "issue_date": ("issue", _OTHERS),
    "total_net": ("net", ("vat", "gross")),
    "total_vat": ("vat", ("net", "gross")),
    "total_gross": ("gross", ("net", "vat")),
}


def _labelled[T](
    sheet: Sheet,
    path: str,
    value: T | None,
    parse: Callable[[str], T | None],
    *,
    printed: Callable[[T], bool],
    xml: T | None,
    adds_up: bool = False,
) -> Iterator[FieldBinding]:
    """Its own label decides. Without one, the XML or an equation can confirm a value."""
    own_kind, foreign_kinds = _LABELLED[path]
    own_labels, foreign_labels = sheet.of(own_kind), sheet.of(*foreign_kinds)
    own = sheet.at(own_labels, parse)
    if value is None:
        if own:
            yield not_found(path, f"its label shows {own[0]}")
        return
    foreign = sheet.at(foreign_labels, parse)
    if isinstance(value, str):
        # A number is compared with the whole slot: a reading may have cut or added characters.
        if any(starts_with(text, value) for text in _join(sheet, own_labels)):
            own = [value]
        if any(starts_with(text, value) for text in _join(sheet, foreign_labels)):
            foreign = [value]
    confirmed = "equals the XML" if xml == value else ""
    if value in own:
        yield ok(path, "at its own label")
    elif own:
        shown = ", ".join(map(str, own))
        if confirmed:
            yield conflict(path, f"{confirmed}, but its label shows {shown}")
        else:
            yield wrong(path, f"its label shows {shown}")
    elif value in foreign:
        yield wrong(path, "stands at the label of another field")
    elif confirmed or adds_up:
        yield ok(path, confirmed or "the totals add up")
    elif not printed(value):
        yield not_found(path, "not on the page as read")
    else:
        yield not_found(path, "no label of this field beside it")


def _head(sheet: Sheet, page: InvoiceDoc, xml: InvoiceDoc | None) -> Iterator[FieldBinding]:
    yield from _labelled(
        sheet,
        "number",
        page.number.value,
        _reference_at,
        printed=lambda v: bool(sheet.words.find(v)),
        xml=xml.number.value if xml else None,
    )
    yield from _labelled(
        sheet,
        "issue_date",
        page.issue_date.value,
        day,
        printed=lambda v: v in sheet.days(),
        xml=xml.issue_date.value if xml else None,
    )
    holds, amounts = _equations(page), sheet.amounts()
    for path in ("total_net", "total_vat", "total_gross"):
        value: Decimal | None = getattr(page, path).value
        stated: Decimal | None = getattr(xml, path).value if xml else None
        yield from _labelled(
            sheet,
            path,
            None if value is None else abs(value),
            amount,
            printed=lambda v: v in amounts,
            xml=stated,
            adds_up=path in holds,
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


def _adjustments(sheet: Sheet, page: InvoiceDoc, xml: InvoiceDoc | None) -> Iterator[FieldBinding]:
    printed: list[tuple[str, Decimal, Decimal | None]] = []
    for label in sheet.of("charge", "allowance"):
        # Words and the rate stand between the label and its amount: "Remise (TVA 20 %) - 3 €".
        rest = re.sub(r"\([^)]*\)", "", sheet.lines[label.line].text[label.end :])
        found = re.search(rf"(?<![\w,.])({NUMBER})(?![\d,.]*\s?%)", rest)
        values = [v] if found and (v := amount(found[1])) is not None else []
        values = values or sheet.at([label], amount)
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
    # An amount that the page shows and the reading lacks belongs to a label without one first.
    places = [i for i, a in enumerate(page.adjustments) if a.amount.value is None]
    places += range(len(page.adjustments), len(page.adjustments) + len(left))
    for i, (_, value, _) in zip(places, left, strict=False):
        yield not_found(f"adjustments.{i}.amount", f"the page shows {value}, which was not read")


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


def _is_read(shown: str, read: set[str], scanned: bool) -> bool:
    """Whether an order number on the page is among those read. A scan confuses O and 0."""
    if shown in read or len(shown) < _SHORTEST_REFERENCE:
        return True
    allowed = len(shown) // CHARACTERS_PER_ERROR if scanned else 0
    return any(0 < Levenshtein.distance(shown, r) <= allowed for r in read)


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
    missed = dict.fromkeys(
        v for v in (*shown, *column) if not _is_read(normalise.reference(v), read, sheet.scanned)
    )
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


def header_bindings(
    sheet: Sheet,
    table: Table,
    page: InvoiceDoc,
    xml: InvoiceDoc | None,
    records: Records,
) -> Iterator[FieldBinding]:
    yield from _head(sheet, page, xml)
    yield from _currency(sheet, page)
    yield from party_bindings(sheet, page, xml, records)
    yield from _adjustments(sheet, page, xml)
    yield from _vat_table(sheet, page, xml)
    yield from _order_references(sheet, table, page, xml, records)
    yield from _ibans(sheet, page, xml, records)
