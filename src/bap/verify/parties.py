"""Supplier and buyer: each value must stand where that party is named."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from rapidfuzz.distance import Levenshtein

from bap.contracts import Company, FieldBinding, InvoiceDoc, PartyFields, Records
from bap.extract.evidence import Match, squeezed
from bap.match import normalise
from bap.verify.page import Sheet, conflict, not_found, ok, wrong

_IDENTIFIERS = {
    "siren": re.compile(r"\d{3} ?\d{3} ?\d{3}(?![ ]?\d)"),
    "siret": re.compile(r"\d{3} ?\d{3} ?\d{3} ?\d{5}"),
    "vat_id": re.compile(r"[A-Z]{2} ?[0-9A-Z]{2} ?\d[\d ]{6,12}\d"),
}
_FACTOR = re.compile(r"(?i)cr[ée]ance\s+c[ée]d[ée]e|\bfactor\b|subrogat")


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
                if (
                    abs(word.x0 - match.x0) > 0.5
                    or abs(word.y0 - match.y0) > (word.y1 - word.y0) / 2
                ):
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


def party_bindings(
    sheet: Sheet, page: InvoiceDoc, xml: InvoiceDoc | None, records: Records
) -> Iterator[FieldBinding]:
    areas = _areas(sheet)
    for who, party, other in (
        ("supplier", page.supplier, xml.supplier if xml else None),
        ("buyer", page.buyer, xml.buyer if xml else None),
    ):
        if (name := party.name.value) is None:
            if sheet.lines:
                yield not_found(f"{who}.name", "every invoice names its parties")
        else:
            yield _name(sheet, areas, who, name, other.name.value if other else None, records)
        yield from _identifiers(sheet, areas, who, party, other, records)
