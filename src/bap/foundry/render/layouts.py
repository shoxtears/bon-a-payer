"""Draws the page of a history in one of the sixteen layouts.

The page is a column of blocks. Each block starts below the one before it and wraps its texts to
its own width, so that nothing overlaps whatever the values are.
"""

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from bap.contracts import AdjustmentKind, Field, History, InvoiceDoc, InvoiceLine, PartyFields
from bap.foundry.render import content, formats
from bap.foundry.render.styles import STYLES, Style
from bap.foundry.render.surface import INK, Surface, font, width, wrap
from bap.foundry.unseen import Look, kind_of, look_of

MARGIN = 40.0
GREY = "#555555"
RULE = "#b8b8b8"
TINT = "#f2f1ee"
SIDEBAR = 135.0
NUMERIC = frozenset({"qty", "price", "rate", "amount"})


@dataclass(frozen=True)
class Row:
    """A label and its value, as in a block of references or of totals."""

    label: str
    value: str
    strong: bool = False


class Page:
    def __init__(self, history: History, style: Style):
        self.history = history
        self.look = look_of(history) or Look()
        if self.look.words:
            style = replace(style, words=style.words | dict(self.look.words))
        if kind_of(history):  # no due date, delivery slip number or assignment to a factor
            notes = tuple(n for n in style.notes if n not in ("due", "note"))
            style = replace(style, notes=notes, factor=False)
        self.style = style
        self.doc: InvoiceDoc = content.printed_document(history)
        self.title = content.title(history) or style.word("title")
        self.extra = content.distractors(history)
        self.supplier_name = self.doc.supplier.name.value or ""
        self.surface = Surface(
            style.family,
            style.landscape,
            f"{self.title} {self.doc.number.value or ''}",
            self.supplier_name,
            history.history_id,
        )
        self.regular = font(style.family)
        self.bold = font(style.family, "Bold")
        self.size = style.size
        self.lead = style.size * 1.35
        self.left = MARGIN + (SIDEBAR + 15 if style.header == "sidebar" else 0)
        self.right = self.surface.width - MARGIN
        self.number_of_page = 1
        self.footer = self._footer_lines()
        self.bottom = self.surface.height - MARGIN - len(self.footer) * (self.size * 1.15) - 8
        self.y = MARGIN

    # --- Text ---------------------------------------------------------------------------------

    def label(self, key: str) -> str:
        return self.style.word(key).format(title=self.title, lower=self.title.lower())

    def number(self, value: Field[Decimal]) -> str:
        return "" if value.value is None else formats.number(value.value, self.style.numbers)

    def money(self, value: Field[Decimal]) -> str:
        text = self.number(value)
        return text + self.style.suffix.replace(" ", formats.NBSP) if text else ""

    def rate(self, value: Field[Decimal]) -> str:
        return f"{self.number(value)}{formats.NBSP}%" if value.value is not None else ""

    def day(self, value: object = None) -> str:
        day = self.doc.issue_date.value if value is None else value
        return formats.day(day, self.style.dates) if isinstance(day, date) else ""

    def write(
        self,
        x: float,
        y: float,
        room: float,
        text: str,
        *,
        bold: bool = False,
        size: float | None = None,
        color: str = INK,
        align: str = "left",
    ) -> float:
        """Wrap ``text`` into ``room`` from the top ``y``; the new top is returned."""
        if not text:
            return y
        size = size or self.size
        name = self.bold if bold else self.regular
        anchor = x + {"left": 0, "right": room, "center": room / 2}[align]
        for part in wrap(text, name, size, room):
            self.surface.text(anchor, y + size, part, name, size, color, align)
            y += size * 1.35
        return y

    def pairs(
        self, x: float, y: float, room: float, rows: Sequence[Row], split: float = 0
    ) -> float:
        """Labels on the left, values on the right, or below when both do not fit."""
        for row in rows:
            size = self.size * (1.15 if row.strong else 1)
            name = self.bold if row.strong else self.regular
            label_room = width(row.label, name, size)
            value_room = width(row.value, name, size)
            if label_room + value_room + 8 <= room:
                self.surface.text(x, y + size, row.label, name, size, INK if row.strong else GREY)
                at = x + split if split and split + value_room <= room else x + room - value_room
                at = max(at, x + label_room + 8)
                self.surface.text(at, y + size, row.value, name, size)
                y += size * 1.45
            else:
                y = self.write(x, y, room, row.label, size=size, color=GREY, bold=row.strong)
                y = self.write(x, y, room, row.value, size=size, bold=row.strong, align="right")
                y += 2
        return y

    # --- Pages --------------------------------------------------------------------------------

    def _footer_lines(self) -> list[str]:
        address = content.supplier_address(self.history)
        first = ", ".join([self.supplier_name, *address.lines()])
        texts = [first] if self.supplier_name else []
        if self.style.ids_in_footer:
            texts.append(" - ".join(self.identifiers(self.doc.supplier)))
        legal = self.look.legal
        texts.append(
            "Pas d'escompte pour règlement anticipé. Pénalités de retard : trois fois le taux "
            "d'intérêt légal. Indemnité forfaitaire de recouvrement : 40\u00a0€."
            if legal is None
            else legal
        )
        if any(line.vat_rate.value == 0 for line in self.doc.lines):
            texts.append("Livraison intracommunautaire exonérée de TVA, article 262 ter I du CGI.")
        if self.style.factor:
            texts.append(
                f"Créance cédée à {self.extra.factor}, 92000 Nanterre, à qui adresser toute "
                f"contestation. Client : {self.doc.buyer.name.value or ''}."
            )
        room = self.right - self.left - 50
        size = self.size * 0.85
        return [part for t in texts if t for part in wrap(t, self.regular, size, room)]

    def close_page(self) -> None:
        size = self.size * 0.85
        y = self.bottom + 8
        self.surface.line(self.left, y - 3, self.right, y - 3, RULE, 0.5)
        for text in self.footer:
            self.surface.text(self.left, y + size, text, self.regular, size, GREY)
            y += self.size * 1.15
        number = f"{self.label('page')} {self.number_of_page}"
        self.surface.text(
            self.right, self.bottom + 8 + size, number, self.regular, size, GREY, "right"
        )
        if self.style.header == "sidebar":
            self.surface.rect(0, 0, 8, self.surface.height, fill=self.style.accent)

    def break_page(self) -> None:
        self.close_page()
        self.surface.next_page()
        self.number_of_page += 1
        reference = self.label("number") + " " + (self.doc.number.value or "")
        self.y = self.write(self.left, MARGIN, self.right - self.left, reference, color=GREY) + 10

    def ensure(self, height: float) -> None:
        if self.y + height > self.bottom:
            self.break_page()

    # --- Header -------------------------------------------------------------------------------

    def identifiers(self, party: PartyFields) -> list[str]:
        values = (("siren", party.siren), ("siret", party.siret), ("vat_id", party.vat_id))
        return [f"{self.label(key)} : {value.value}" for key, value in values if value.value]

    def logo(self, x: float, y: float) -> None:
        """A mark of three simple shapes, the same for one supplier."""
        supplier = self.history.records.suppliers[0].supplier_id
        rng = random.Random(f"logo:{supplier}")  # noqa: S311
        color = self.style.accent
        other = rng.choice(("#c98a1b", "#4f8a8b", "#8c8c8c", "#b5523b", "#6a7f3f"))
        draw = self.surface
        match rng.randrange(5):
            case 0:
                draw.circle(x + 13, y + 15, 13, color)
                draw.rect(x + 14, y + 12, 20, 20, fill=other)
            case 1:
                draw.polygon([(x, y + 30), (x + 17, y), (x + 34, y + 30)], color)
                draw.polygon([(x + 9, y + 30), (x + 17, y + 16), (x + 25, y + 30)], other)
            case 2:
                for i, height in enumerate((14, 30, 22)):
                    draw.rect(x + 12 * i, y + 32 - height, 9, height, fill=(color, other)[i % 2])
            case 3:
                draw.circle(x + 16, y + 16, 16, color)
                draw.circle(x + 16, y + 16, 9, "#ffffff")
                draw.circle(x + 16, y + 16, 4, other)
            case _:
                draw.polygon([(x + 16, y), (x + 32, y + 16), (x + 16, y + 32), (x, y + 16)], color)
                draw.polygon([(x + 16, y + 9), (x + 23, y + 16), (x + 16, y + 23)], other)

    def seller(self, x: float, y: float, room: float, align: str = "left") -> float:
        y = self.write(x, y, room, self.supplier_name, bold=True, size=self.size * 1.5, align=align)
        for text in content.supplier_address(self.history).lines():
            y = self.write(x, y, room, text, align=align)
        if not self.style.ids_in_footer:
            for text in self.identifiers(self.doc.supplier):
                y = self.write(x, y, room, text, color=GREY, align=align)
        return y

    def references(self) -> list[Row]:
        """Number, date and order numbers, among the confusable ones of this layout."""
        rows: list[Row] = []
        if self.doc.number.value:
            rows.append(Row(self.label("number"), self.doc.number.value))
        if "note" in self.style.notes:
            rows.append(Row(self.label("note"), self.extra.delivery_note))
        if self.doc.issue_date.value:
            rows.append(Row(self.label("date"), self.day()))
        if "due" in self.style.notes:
            rows.append(Row(self.label("due"), self.day(self.extra.due_date)))
        if "delivered" in self.style.notes and self.doc.issue_date.value:
            delivered = content.delivery_date(self.history, self.doc.issue_date.value)
            rows.append(Row(self.label("delivered"), self.day(delivered)))
        if "customer" in self.style.notes:
            rows.append(Row(self.label("customer"), self.extra.customer_number))
        orders = ", ".join(r.value for r in self.doc.order_references if r.value)
        if orders:
            rows.append(Row(self.label("order"), orders))
        return rows

    def heading(self, x: float, y: float, room: float, align: str = "left") -> float:
        text = self.title
        return self.write(
            x, y, room, text, bold=True, size=self.size * 2.2, color=self.style.accent, align=align
        )

    def meta(self, x: float, y: float, room: float) -> float:
        rows = self.references()
        match self.style.meta:
            case "grid":
                return self.grid(y, rows)
            case "sentence":
                text = " - ".join(f"{r.label} {r.value}" for r in rows)
                return self.write(x, y, room, text, size=self.size * 1.1)
            case _:
                return self.pairs(x, y, room, rows)

    def grid(self, y: float, rows: Sequence[Row]) -> float:
        """Boxed cells across the page, each a label over its value."""
        per_row = max(1, len(rows) if len(rows) <= 5 else min(5, (len(rows) + 1) // 2))
        cell = (self.right - self.left) / per_row
        y += 4
        for start in range(0, len(rows), per_row):
            part = rows[start : start + per_row]
            bottom = y
            for i, row in enumerate(part):
                x = self.left + i * cell + 5
                below = self.write(
                    x, y + 3, cell - 10, row.label, size=self.size * 0.85, color=GREY
                )
                bottom = max(bottom, self.write(x, below, cell - 10, row.value, bold=True))
            for i in range(len(part)):
                self.surface.rect(self.left + i * cell, y, cell, bottom - y + 4, stroke=RULE)
            y = bottom + 4
        return y

    def header(self) -> None:
        style = self.style
        left, right = self.left, self.right
        full = right - left
        half = full * 0.46
        apart = right - half
        stack = style.meta == "stack"
        match style.header:
            case "classic":
                self.logo(left, self.y)
                a = self.seller(left, self.y + 40, half)
                b = self.heading(apart, self.y, half, "right")
                if stack:
                    b = self.meta(apart, b + 6, half)
                self.y = max(a, b)
            case "reverse":
                a = self.heading(left, self.y, half)
                if stack:
                    a = self.meta(left, a + 6, half)
                self.logo(right - 34, self.y)
                b = self.seller(apart, self.y + 40, half, "right")
                self.y = max(a, b)
            case "banner":
                name_lines = wrap(self.supplier_name, self.bold, self.size * 1.6, full * 0.6)
                band = 26 + len(name_lines) * self.size * 2.2
                title_lines = wrap(self.title, self.bold, self.size * 2, half - 12)
                if len(title_lines) > 1:
                    band = max(band, 20 + len(title_lines) * self.size * 2.7)
                self.surface.rect(left, self.y, full, band, fill=style.accent)
                self.write(
                    left + 12, self.y + 12, full * 0.6, self.supplier_name,
                    bold=True, size=self.size * 1.6, color="#ffffff",
                )  # fmt: skip
                self.write(
                    apart, self.y + 10, half - 12, self.title,
                    bold=True, size=self.size * 2, color="#ffffff", align="right",
                )  # fmt: skip
                self.y += band + 10
                self.logo(right - 34, self.y)
                a = self.y
                for text in content.supplier_address(self.history).lines():
                    a = self.write(left, a, half, text)
                if not style.ids_in_footer:
                    for text in self.identifiers(self.doc.supplier):
                        a = self.write(left, a, half, text, color=GREY)
                b = self.meta(apart, self.y + 40, half) if stack else self.y + 34
                self.y = max(a, b)
            case "centered":
                self.logo(left + full / 2 - 17, self.y)
                self.y = self.seller(left, self.y + 40, full, "center") + 6
                self.surface.line(left, self.y, right, self.y, style.accent, 1.2)
                self.y = self.heading(left, self.y + 8, full, "center")
                if stack:
                    self.y = self.meta(left + full * 0.25, self.y + 6, full * 0.5)
            case "minimal":
                a = self.heading(left, self.y, half)
                if stack:
                    a = self.meta(left, a + 6, half)
                b = self.seller(apart, self.y, half, "right")
                self.y = max(a, b)
            case _:  # sidebar
                self.logo(MARGIN, self.y)
                a = self.seller(MARGIN, self.y + 40, SIDEBAR)
                self.surface.line(left - 8, self.y, left - 8, a, RULE, 0.8)
                b = self.heading(left, self.y, full)
                if stack:
                    b = self.meta(left, b + 6, min(full, 270))
                self.y = max(a, b)
        self.y += 12
        if style.meta != "stack":
            self.y = self.meta(left, self.y, full) + 10

    def parties(self) -> None:
        """The buyer and, in some layouts, where the goods went."""
        style = self.style
        full = self.right - self.left
        room = full * 0.44
        x = self.right - room if style.buyer == "right" else self.left
        other = self.left if style.buyer == "right" else self.right - room
        top = self.y
        pad = 8 if style.buyer == "boxed" else 0
        y = self.write(x + pad, top + pad, room - 2 * pad, self.label("buyer"), color=GREY)
        name = self.doc.buyer.name.value or ""
        y = self.write(x + pad, y, room - 2 * pad, name, bold=True)
        address = content.buyer_address(self.history, self.doc.buyer.siren.value)
        for text in [*address.lines(), *self.identifiers(self.doc.buyer)]:
            y = self.write(x + pad, y, room - 2 * pad, text)
        if pad:
            y += pad
            self.surface.rect(x, top, room, y - top, stroke=style.accent)
        if style.ship:
            below = self.write(other, top, room, self.label("ship"), color=GREY)
            street, postcode, city = content.WAREHOUSE
            for text in (name, "Entrepôt", street, f"{postcode} {city}"):
                below = self.write(other, below, room, text)
            y = max(y, below)
        self.y = y + 14

    # --- Items --------------------------------------------------------------------------------

    def cells(self, line: InvoiceLine) -> dict[str, str]:
        unit = self.style.unit(line.unit.value) if line.unit.value else ""
        return {
            "code": line.article.value or "",
            "desc": line.description.value or "",
            "qty": self.number(line.quantity),
            "unit": unit,
            "price": self.money(line.unit_price),
            "rate": self.rate(line.vat_rate),
            "amount": self.money(line.net),
            "line_order": line.order_reference.value or "",
        }

    def columns(self, rows: list[dict[str, str]]) -> tuple[list[tuple[str, float]], float]:
        """Each column with its width, and the font size at which they fit."""
        keys = [k for k in self.style.columns if any(r[k] for r in rows)]
        size = self.size
        full = self.right - self.left
        while True:
            widths: dict[str, float] = {}
            for key in keys:
                if key == "desc":
                    continue
                head = max(width(w, self.bold, size) for w in self.label(key).split(" "))
                body = max((width(r[key], self.regular, size) for r in rows), default=0)
                widths[key] = max(head, body) + 9
            rest = full - sum(widths.values())
            if rest >= 135:
                break
            # A narrow table puts the order number, then the code, under the description.
            if "line_order" in keys:
                keys.remove("line_order")
            elif "code" in keys:
                keys.remove("code")
            else:
                size -= 0.25
        return [(k, rest if k == "desc" else widths[k]) for k in keys], size

    def table(self) -> None:
        rows = [self.cells(line) for line in self.doc.lines]
        if not rows:
            return
        columns, size = self.columns(rows)
        shown = {key for key, _ in columns}
        for row in rows:
            under = [
                f"{self.label(key)} {row[key]}"
                for key in ("code", "line_order")
                if key not in shown and row[key]
            ]
            row["under"] = " - ".join(under)
        style = self.style
        lead = size * 1.35

        def cell(x: float, y: float, w: float, key: str, text: list[str], bold: bool) -> None:
            name = self.bold if bold else self.regular
            right = key in NUMERIC
            for i, part in enumerate(text):
                at = x + w - 4 if right else x + 4
                align = "right" if right else "left"
                self.surface.text(at, y + size + i * lead, part, name, size, INK, align)

        def head() -> None:
            titles = [wrap(self.label(k), self.bold, size, w - 8) for k, w in columns]
            height = max(len(t) for t in titles) * lead + 6
            if style.table != "plain":
                self.surface.rect(self.left, self.y, self.right - self.left, height, fill=TINT)
            x = self.left
            for (key, w), text in zip(columns, titles, strict=True):
                cell(x, self.y + 2, w, key, text, True)
                x += w
            self.y += height
            self.surface.line(self.left, self.y, self.right, self.y, style.accent, 1)

        self.ensure(4 * lead + 20)
        head()
        carried = Decimal(0)
        for number, (row, line) in enumerate(zip(rows, self.doc.lines, strict=True)):
            texts: list[list[str]] = []
            for key, w in columns:
                if key == "desc":
                    parts = wrap(row[key], self.regular, size, w - 8)
                    if row["under"]:
                        parts += wrap(row["under"], self.regular, size, w - 8)
                    texts.append(parts)
                else:
                    texts.append([row[key]] if row[key] else [])
            height = max(1, *(len(t) for t in texts)) * lead + 5
            if self.y + height > self.bottom:
                self.break_page()
                if style.repeat_header:
                    head()
                if style.carry:
                    value = Field[Decimal](value=carried)
                    self.y = self.pairs(
                        self.right - 220, self.y + 3, 220,
                        [Row(self.label("carried"), self.money(value))],
                    )  # fmt: skip
            if style.table == "zebra" and number % 2:
                self.surface.rect(self.left, self.y, self.right - self.left, height, fill=TINT)
            x = self.left
            for (key, w), text in zip(columns, texts, strict=True):
                cell(x, self.y + 1, w, key, text, False)
                if style.table == "boxed":
                    self.surface.rect(x, self.y, w, height, stroke=RULE)
                x += w
            self.y += height
            if style.table == "ruled":
                self.surface.line(self.left, self.y, self.right, self.y, RULE, 0.4)
            carried += line.net.value or 0
        self.surface.line(self.left, self.y, self.right, self.y, style.accent, 0.8)
        self.y += 10

    def fields(self, line: InvoiceLine) -> list[str]:
        """The values of a line as labelled pieces of text."""
        row = self.cells(line)
        quantity = f"{row['qty']}{formats.NBSP}{row['unit']}".strip(formats.NBSP)
        pieces = [(self.label("code"), row["code"]), (self.label("qty"), quantity)]
        pieces += [(self.label(k), row[k]) for k in ("price", "rate", "line_order", "amount")]
        return [f"{label}{formats.NBSP}: {value}" for label, value in pieces if value]

    def records(self) -> None:
        """One block per line: the description, then its fields side by side."""
        full = self.right - self.left
        for position, line in enumerate(self.doc.lines, 1):
            title = f"{position}. {line.description.value or ''}"
            rows: list[list[str]] = [[]]
            used = 0.0
            for piece in self.fields(line):
                w = width(piece, self.regular, self.size) + 16
                if rows[-1] and used + w > full - 14:
                    rows.append([])
                    used = 0.0
                rows[-1].append(piece)
                used += w
            self.ensure((len(rows) + 1) * self.lead + 16)
            self.y = self.write(self.left, self.y, full, title, bold=True)
            for row in rows:
                x = self.left + 14
                for piece in row:
                    self.surface.text(x, self.y + self.size, piece, self.regular, self.size)
                    x += width(piece, self.regular, self.size) + 16
                self.y += self.lead
            self.surface.line(self.left, self.y + 3, self.right, self.y + 3, RULE, 0.4)
            self.y += 7
        self.y += 6

    def cards(self) -> None:
        """Two columns of line items, read row by row."""
        gap = 24.0
        room = (self.right - self.left - gap) / 2
        lines = list(enumerate(self.doc.lines, 1))
        for start in range(0, len(lines), 2):
            pair = lines[start : start + 2]
            blocks: list[tuple[list[str], list[str]]] = []
            for position, line in pair:
                head = wrap(
                    f"{position}. {line.description.value or ''}", self.bold, self.size, room
                )
                body = wrap("  ".join(self.fields(line)), self.regular, self.size, room)
                blocks.append((head, body))
            height = max(len(h) + len(b) for h, b in blocks) * self.lead + 10
            self.ensure(height)
            for column, (head, body) in enumerate(blocks):
                x = self.left + column * (room + gap)
                y = self.y
                for i, part in enumerate(head + body):
                    name = self.bold if i < len(head) else self.regular
                    self.surface.text(x, y + self.size, part, name, self.size)
                    y += self.lead
            self.y += height
            self.surface.line(self.left, self.y - 5, self.right, self.y - 5, RULE, 0.4)
        self.y += 8

    def prose(self) -> None:
        """Line details in running text."""
        full = self.right - self.left
        for line in self.doc.lines:
            row = self.cells(line)
            text = f"{row['desc']}"
            if row["code"]:
                text += f" (réf. {row['code']})"
            text += f" : {row['qty']} {row['unit']} au prix unitaire de {row['price']}"
            text += f", soit {row['amount']} hors taxes, TVA {row['rate']}"
            if row["line_order"]:
                text += f", sur votre commande {row['line_order']}"
            parts = wrap(text + ".", self.regular, self.size, full)
            self.ensure(len(parts) * self.lead + 5)
            self.y = self.write(self.left, self.y, full, text + ".") + 5
        self.y += 8

    # --- Totals -------------------------------------------------------------------------------

    def total_rows(self) -> list[Row]:
        rows: list[Row] = []
        for a in self.doc.adjustments:
            sign = f"-{formats.NBSP}" if a.kind is AdjustmentKind.ALLOWANCE else ""
            label = f"{a.label.value} ({self.label('rate')}{formats.NBSP}{self.rate(a.vat_rate)})"
            rows.append(Row(label, sign + self.money(a.amount)))
        if self.doc.total_net.value is not None:
            rows.append(Row(self.label("net"), self.money(self.doc.total_net)))
        if not self.style.vat_table:
            for v in self.doc.vat_table:
                label = f"{self.label('rate')} {self.rate(v.rate)} / {self.money(v.base)}"
                rows.append(Row(label, self.money(v.tax)))
        if self.doc.total_vat.value is not None:
            rows.append(Row(self.label("vat"), self.money(self.doc.total_vat)))
        if self.doc.total_gross.value is not None:
            rows.append(Row(self.label("gross"), self.money(self.doc.total_gross), strong=True))
        if self.look.settled:
            taken, rest = self.look.settled
            minus = f"-{formats.NBSP}{self.money(self.doc.total_gross)}"
            nil = self.money(Field[Decimal](value=Decimal("0.00")))
            rows += [Row(taken, minus), Row(rest, nil, strong=True)]
        return rows

    def vat_cells(self) -> tuple[list[tuple[str, str, str]], list[float]]:
        """The VAT table with its heading, and the width of each column."""
        cells = [(self.label("rate"), self.label("base"), self.label("tax"))]
        cells += [
            (self.rate(v.rate), self.money(v.base), self.money(v.tax)) for v in self.doc.vat_table
        ]
        columns = zip(*cells, strict=True)
        return cells, [max(width(t, self.bold, self.size) for t in c) + 14 for c in columns]

    def vat_block(self, x: float, y: float) -> float:
        cells, widths = self.vat_cells()
        for number, row in enumerate(cells):
            at = x
            name = self.bold if number == 0 else self.regular
            for text, w in zip(row, widths, strict=True):
                at += w
                self.surface.text(at - 3, y + self.size, text, name, self.size, INK, "right")
            y += self.lead
            if number == 0:
                self.surface.line(x, y + 2, at, y + 2, RULE, 0.6)
                y += 3
        return y

    def totals(self) -> None:
        style = self.style
        rows = self.total_rows()
        full = self.right - self.left
        room = min(250.0, full * 0.5)
        table = style.vat_table and bool(self.doc.vat_table)
        table_width = sum(self.vat_cells()[1])
        vat_height = (len(self.doc.vat_table) + 1) * self.lead + 8 if table else 0
        if style.totals == "band":
            self.ensure(vat_height + (len(rows) + 4) // 5 * self.lead * 3 + 10 + self.lead)
        else:
            stacked = table and table_width + room + 20 > full
            list_height = (len(rows) + 1) * self.size * 1.6
            self.ensure(list_height + vat_height if stacked else max(list_height, vat_height))
        if style.totals == "band":
            if table:
                self.y = self.vat_block(self.left, self.y) + 8
            self.y = self.grid(self.y, rows) + 10
            if not style.suffix:
                self.y = self.write(
                    self.left, self.y, full, self.label("currency_note"), color=GREY
                )
            return
        x = self.left if style.totals == "left" else self.right - room
        below = self.y
        if table:
            if table_width + room + 20 > full:  # not side by side
                self.y = self.vat_block(self.left, self.y) + 8
            else:
                other = self.right - table_width if style.totals == "left" else self.left
                below = self.vat_block(other, self.y)
        end = self.pairs(x, self.y, room, rows)
        if not style.suffix:
            end = self.write(x, end, room, self.label("currency_note"), color=GREY)
        self.y = max(below, end) + 14

    def bank(self) -> None:
        texts = [
            f"{self.label('iban')} : {formats.iban(i.value)}" for i in self.doc.ibans if i.value
        ]
        if not texts:
            return
        full = self.right - self.left
        boxed = self.style.bank == "box"
        self.ensure((len(texts) + 1) * self.lead * 2)
        top = self.y
        y = top + (8 if boxed else 0)
        for text in texts:
            y = self.write(self.left + (8 if boxed else 0), y, full - 16, text)
        if boxed:
            y += 8
            self.surface.rect(self.left, top, full, y - top, stroke=self.style.accent)
        self.y = y + 10

    def mentions(self, texts: tuple[str, ...], *, bold: bool = False) -> None:
        full = self.right - self.left
        name = self.bold if bold else self.regular
        for text in content.mentions(self.history, texts, self.day()):
            self.ensure(len(wrap(text, name, self.size, full)) * self.lead + 4)
            self.y = self.write(self.left, self.y, full, text, bold=bold) + 4

    def closing(self) -> None:
        """What stands below the totals: a stamp, mentions, a box to sign."""
        look = self.look
        if look.stamp:
            size = self.size * 2
            w = width(look.stamp, self.bold, size) + 24
            self.ensure(size + 26)
            x = self.right - w
            self.surface.rect(x, self.y, w, size + 16, stroke=self.style.accent)
            self.surface.text(x + 12, self.y + size + 6, look.stamp, self.bold, size,
                              self.style.accent)  # fmt: skip
            self.y += size + 26
        self.mentions(look.bottom)
        if look.sign:
            self.ensure(70)
            x = self.right - 220
            end = self.write(x + 6, self.y + 4, 208, look.sign, color=GREY)
            self.surface.rect(x, self.y, 220, end - self.y + 40, stroke=RULE)
            self.y = end + 50

    def draw(self) -> bytes:
        style = self.style
        self.header()
        self.parties()
        self.mentions(self.look.top, bold=True)
        if style.bank == "top":
            self.bank()
        if style.suffix == "" and style.totals == "top":
            self.y = self.write(self.left, self.y, 200, self.label("currency_note"), color=GREY)
        if style.totals == "top":
            self.totals()
        items: Callable[[], None] = {
            "table": self.table,
            "records": self.records,
            "cards": self.cards,
            "prose": self.prose,
        }[style.items]
        items()
        if style.totals != "top":
            self.totals()
        self.closing()
        if style.bank != "top":
            self.bank()
        self.close_page()
        return self.surface.finish()


def draw_pdf(history: History) -> bytes:
    if history.layout is None:
        raise ValueError("a history with a page names its layout")
    return Page(history, STYLES[history.layout]).draw()
