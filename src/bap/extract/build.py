"""From printed values to an ``InvoiceDoc``. A value that the page words do not hold is not read."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    BBox,
    Evidence,
    Field,
    InvoiceDoc,
    InvoiceLine,
    Number,
    PartyFields,
    VatRow,
)
from bap.extract import convert, printed
from bap.extract.evidence import Match, Words
from bap.extract.title import headings
from bap.read.page import Page


@dataclass(frozen=True)
class Built:
    doc: InvoiceDoc
    rejected: int
    """Values that were not on the page."""
    unreadable: int
    """Values that are on the page and could not be converted."""


def _spaceless(text: str) -> str:
    return "".join(text.split()).upper()


def _collapsed(text: str) -> str:
    return " ".join(text.split())


class _Builder:
    def __init__(self, pages: Sequence[Page]) -> None:
        self.words = Words(pages)
        self.rejected = 0
        self.unreadable = 0
        self.near: Match | None = None
        """The place of the current table row, to choose between equal values."""

    def field[T](self, text: str, convert_text: Callable[[str], T | None]) -> Field[T]:
        if not text.strip():
            return Field[T]()
        matches = self.words.find(text)
        if not matches:
            self.rejected += 1
            return Field[T]()
        value = convert_text(text)
        if value is None:
            self.unreadable += 1
            return Field[T]()
        match = self._closest(matches)
        evidence = Evidence(
            source=match.source,
            text=match.text,
            page=match.page,
            bbox=BBox(x0=match.x0, y0=match.y0, x1=match.x1, y1=match.y1),
        )
        return Field[T](value=value, evidence=(evidence,))

    def _closest(self, matches: list[Match]) -> Match:
        near = self.near
        if near is None:
            return matches[0]
        return min(matches, key=lambda m: (m.page != near.page, abs(m.y0 - near.y0)))

    def text(self, value: str) -> Field[str]:
        return self.field(value, _collapsed)

    def identifier(self, value: str) -> Field[str]:
        return self.field(value, _spaceless)

    def number(self, value: str) -> Field[Number]:
        return self.field(value, convert.number)

    def unsigned(self, value: str) -> Field[Number]:
        return self.field(value, _unsigned)

    def party(self, party: printed.Party) -> PartyFields:
        return PartyFields(
            name=self.text(party.n),
            siren=self.identifier(party.siren),
            siret=self.identifier(party.siret),
            vat_id=self.identifier(party.vat),
        )

    def anchor(self, line: printed.Line, after: Match | None) -> Match | None:
        """Where a line of the table stands: its first place below the line before."""
        matches = self.words.find(line.d) or self.words.find(line.a)
        if after is None:
            return matches[0] if matches else None
        below = [m for m in matches if (m.page, m.y0) > (after.page, after.y0)]
        return below[0] if below else None

    def lines(self, lines: Sequence[printed.Line]) -> tuple[InvoiceLine, ...]:
        built: list[InvoiceLine] = []
        last: Match | None = None
        for line in lines:
            self.near = self.anchor(line, last)
            last = self.near or last
            item = InvoiceLine(
                article=self.text(line.a),
                description=self.text(line.d),
                quantity=self.number(line.q),
                unit=self.field(line.u, convert.unit),
                unit_price=self.number(line.p),
                vat_rate=self.number(line.v),
                net=self.number(line.t),
                order_reference=self.text(line.o),
            )
            if item != InvoiceLine():
                built.append(item)
        self.near = None
        return tuple(built)


def _unsigned(value: str) -> Decimal | None:
    number = convert.number(value)
    return None if number is None else number.copy_abs()


def build(values: printed.Printed, pages: Sequence[Page]) -> Built:
    builder = _Builder(pages)
    # An order number or an account that was reported and is not on the page stays in its list
    # as an unread field, so that the checks on it report missing.
    references = (number for number in dict.fromkeys(values.po) if number.strip())
    supplier, buyer = builder.party(values.s), builder.party(values.b)
    doc = InvoiceDoc(
        # The names as the model reported them: a name that the page words did not confirm is
        # still no heading.
        document_type=headings(pages, (values.s.n, values.b.n)),
        number=builder.text(values.no),
        issue_date=builder.field(values.date, convert.day),
        currency=builder.field(values.cur, convert.currency),
        supplier=supplier,
        buyer=buyer,
        order_references=tuple(map(builder.text, references)),
        lines=builder.lines(values.l),
        adjustments=tuple(
            Adjustment(
                kind=AdjustmentKind(a.k),
                label=builder.text(a.l),
                amount=builder.unsigned(a.a),
                vat_rate=builder.number(a.v),
            )
            for a in values.adj
        ),
        vat_table=tuple(
            VatRow(rate=builder.number(r.r), base=builder.number(r.b), tax=builder.number(r.t))
            for r in values.vt
        ),
        total_net=builder.number(values.net),
        total_vat=builder.number(values.tax),
        total_gross=builder.number(values.gross),
        ibans=tuple(builder.identifier(i) for i in values.iban if i.strip()),
    )
    return Built(doc, builder.rejected, builder.unreadable)
