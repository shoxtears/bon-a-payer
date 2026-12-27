"""The line table: columns by the words of its header, rows by what stands in them."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal

from rapidfuzz.distance import Levenshtein

from bap.contracts import FieldBinding, InvoiceDoc, InvoiceLine
from bap.extract import convert
from bap.extract.evidence import CHARACTERS_PER_ERROR, squeezed
from bap.read.page import Word
from bap.verify.page import Line, Sheet, conflict, not_found, ok, wrong

_HEADERS = {
    "article": r"r[ée]f\.?|r[ée]f[ée]rence|article|code",
    "description": r"d[ée]signation|nature|description|libell[ée]",
    "quantity": r"qt[ée]\.?|quantit[ée]|qty",
    "unit": r"unit[ée]|u\.",
    "unit_price": r"p\.?u\.?(?:ht|net)?|prix",
    "vat_rate": r"tva|taux",
    "order_reference": r"commande|cde",
    # A scan can lose the space in "Total HT".
    "net": r"(?:montant|total|net)(?:ht)?",
}
# Second words of a header, which belong to the column before them.
_TAILS = r"ht|net|ligne|unitaire|h\.t\.|des|marchandises"
_END = re.compile(
    r"(?i)^(?:tva\b|t\.v\.a|base\b|total|montant|h\.t\.|iban|emballage|frais|port\b|remise"
    r"|escompte|net\b|rabais|transport|pas d.escompte)"
)
# The order number may wrap on to a line of its own.
_SUBLINE = re.compile(r"(?i)^r[ée]f\.\s*(\S+)(\s*[-\u2013]\s*commande(?:\s+(\S+))?)?$")
# With the spaces that separate thousands.
_NUMERIC = re.compile(r"-?\d[\d.,]*(?:[ \u00a0\u202f]\d{3}[\d,]*)*\s?(?:€|EUR|%)?")
_LEFT = ("article", "description", "unit", "order_reference")
_NUMBERS = ("quantity", "unit_price", "vat_rate", "net")
_FACTORS = {"quantity", "unit_price", "net"}
# Fields that a check reads: only these are reported as missing.
_WANTED = ("article", "quantity", "unit_price", "vat_rate", "net", "order_reference")


@dataclass(frozen=True)
class Token:
    text: str
    x0: float
    x1: float
    height: float


@dataclass
class Row:
    cells: dict[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True)
class Table:
    rows: tuple[Row, ...]
    columns: frozenset[str]


def _split(word: Word) -> list[Word]:
    """A scan can read a rate and the amount after it as one word: "5,5% 50,40"."""
    cut = re.search(r"%\s*(?=\d)", word.text)
    if not cut:
        return [word]
    at = word.x0 + (word.x1 - word.x0) * cut.end() / len(word.text)
    first = replace(word, text=word.text[: cut.start() + 1], x1=at)
    return [first, replace(word, text=word.text[cut.end() :], x0=at)]


def _tokens(words: Sequence[Word]) -> list[Token]:
    """Words, with the parts of one amount kept together."""
    groups: list[list[Word]] = []
    for word in (part for whole in words for part in _split(whole)):
        if groups:
            last = groups[-1][-1]
            close = word.x0 - last.x1 < 0.8 * (word.y1 - word.y0)
            suffix = word.text in ("€", "EUR", "%") and re.search(r"\d$", last.text)
            thousands = re.fullmatch(r"-?\d{1,3}", last.text) and re.fullmatch(
                r"\d{3}(?:,\d+)?\s?€?", word.text
            )
            if close and (suffix or thousands):
                groups[-1].append(word)
                continue
        groups.append([word])
    return [
        Token(" ".join(w.text for w in g), g[0].x0, g[-1].x1, g[0].y1 - g[0].y0) for g in groups
    ]


def _header(line: Line) -> dict[str, tuple[float, float]]:
    """The extent of each column header, or nothing when the line heads no line table."""
    columns: dict[str, tuple[float, float]] = {}
    previous = ""
    for word in line.words:
        # A second word of a header, next to the first: "PU net", "Net HT".
        close = previous and word.x0 - columns[previous][1] < word.y1 - word.y0
        name = next((n for n, p in _HEADERS.items() if re.fullmatch(f"(?i)(?:{p})", word.text)), "")
        # "Net" also names a column of its own, after any header but the price.
        tail = not name or name in columns or previous == "unit_price"
        if close and tail and re.fullmatch(f"(?i)(?:{_TAILS})", word.text):
            columns[previous] = (columns[previous][0], word.x1)
            continue
        if name and name not in columns:
            columns[name] = (word.x0, word.x1)
            previous = name
    # A stamp can cover one header: the column of the codes then stands in for the description.
    if "description" not in columns and {"article", "unit_price", "net"} <= columns.keys():
        columns["description"] = (columns["article"][1], columns["article"][1])
    return columns if {"description", "quantity"} <= columns.keys() else {}


def _column(token: Token, previous: Token | None, columns: dict[str, tuple[float, float]]) -> str:
    numeric = _NUMERIC.fullmatch(token.text) is not None
    # A number that follows a word without a column gap is part of the text: "Beurre 300 g".
    joined = previous is not None and token.x0 - previous.x1 < 0.5 * token.height
    if numeric and joined and previous and not _NUMERIC.fullmatch(previous.text):
        numeric = False

    def distance(name: str) -> float:
        x0, x1 = columns[name]
        edge = abs(token.x0 - x0) if name in _LEFT else abs(token.x1 - x1)
        return min(edge, abs((token.x0 + token.x1) - (x0 + x1)) / 2)

    # A scan reads the litre "l" as "1".
    if token.text == "1" and "unit" in columns and distance("unit") < token.height:
        return "unit"
    if numeric:
        if "%" in token.text and "vat_rate" in columns:
            return "vat_rate"
        # An article code or an order number can look like a number, but has no comma.
        plain = not re.search(r"[,€%]|EUR", token.text)
        # A percent sign has gone to the rate column above, and money is no rate.
        money = re.search(r"€|EUR|,\d\d", token.text) is not None
        names = [n for n in columns if n in _NUMBERS or (plain and n == "article")]
        if money and "net" in columns:
            names = [n for n in names if n != "vat_rate"]
        if plain and "order_reference" in columns and len(token.text) > 6:
            names.append("order_reference")
        if names:
            best = min(names, key=distance)
            # An amount with cents is no part of a description, however long it is.
            if money or distance(best) < 3 * token.height:
                return best
        return "description"
    if "unit" in columns and convert.unit(token.text) and distance("unit") < 2 * token.height:
        return "unit"
    for name in ("order_reference", "article"):
        if (
            name in columns
            and any(c.isdigit() for c in token.text)
            and abs(token.x0 - columns[name][0]) < 4.5 * token.height
        ):
            return name
    return "description"


def _cells(line: Line, columns: dict[str, tuple[float, float]]) -> dict[str, str]:
    cells: dict[str, list[str]] = {}
    previous: Token | None = None
    for token in _tokens(line.words):
        cells.setdefault(_column(token, previous, columns), []).append(token.text)
        previous = token
    return {name: " ".join(parts) for name, parts in cells.items()}


def read_table(sheet: Sheet) -> Table:
    """The rows of the line table. Also marks its lines, so that they are not read as labels."""
    rows: list[Row] = []
    found: set[str] = set()
    columns: dict[str, tuple[float, float]] = {}
    page = 0
    wrapped = False
    for i, line in enumerate(sheet.lines):
        if header := _header(line):
            columns, page = header, line.page
            found |= columns.keys()
            sheet.table_lines.add(i)
            continue
        if not columns or line.page != page:
            continue
        if _END.match(line.text):
            columns = {}
            continue
        if re.fullmatch(rf"(?i)(?:(?:{_TAILS})\s*)+", line.text):
            sheet.table_lines.add(i)
            continue
        if (sub := _SUBLINE.match(line.text)) and rows:
            rows[-1].cells["article"] = sub[1]
            found.add("article")
            if sub[3]:
                rows[-1].cells["order_reference"] = sub[3]
                found.add("order_reference")
            wrapped = bool(sub[2]) and not sub[3]
            sheet.table_lines.add(i)
            continue
        if wrapped and len(line.words) == 1:
            rows[-1].cells["order_reference"] = line.text
            found.add("order_reference")
            wrapped = False
            sheet.table_lines.add(i)
            continue
        cells = _cells(line, columns)
        # A scan can lose a figure that stands alone, so two of the three make a row.
        if len(cells.keys() & {"quantity", "unit_price", "net"}) >= 2:
            rows.append(Row(cells))
        elif rows and set(cells) == {"description"}:
            if line.words[0].x0 < columns["description"][0] - 2 * line.height:
                continue
            # A scan can lose the first line of a description and keep the second.
            above = rows[-1].cells.get("description")
            below = cells["description"]
            rows[-1].cells["description"] = f"{above} {below}" if above else below
        else:
            continue
        sheet.table_lines.add(i)
    return Table(tuple(rows), frozenset(found))


def _printed(key: str, text: str) -> object:
    if key in _NUMBERS:
        value = convert.number(text)
        return text if value is None else value
    if key == "unit":
        return convert.unit(text)
    return " ".join(text.split())


def _value(line: InvoiceLine, key: str) -> object:
    value: object = getattr(line, key).value
    return value


def _align(lines: Sequence[InvoiceLine], rows: Sequence[Row]) -> list[int | None]:
    """The row of each line: both in order, with as many equal values as possible."""
    same = [
        [
            sum(
                _value(line, key) is not None and _value(line, key) == _printed(key, text)
                for key, text in row.cells.items()
            )
            for row in rows
        ]
        for line in lines
    ]
    best = [[0] * (len(rows) + 1) for _ in range(len(lines) + 1)]
    for i in reversed(range(len(lines))):
        for j in reversed(range(len(rows))):
            paired = best[i + 1][j + 1] + same[i][j] if same[i][j] else 0
            best[i][j] = max(paired, best[i + 1][j], best[i][j + 1])
    found: list[int | None] = []
    i = j = 0
    while i < len(lines):
        if j < len(rows) and same[i][j] and best[i][j] == best[i + 1][j + 1] + same[i][j]:
            found.append(j)
            i, j = i + 1, j + 1
        elif j < len(rows) and best[i][j] == best[i][j + 1]:
            j += 1
        else:
            found.append(None)
            i += 1
    return found


def adds_up(line: InvoiceLine) -> bool:
    quantity, price, net = line.quantity.value, line.unit_price.value, line.net.value
    if quantity is None or price is None or net is None:
        return False
    return abs((quantity * price).quantize(Decimal("0.01"), ROUND_HALF_UP) - net) <= Decimal("0.01")


def _digits(value: object) -> str:
    return re.sub(r"\D", "", str(value))


def _judge(
    path: str,
    key: str,
    value: object,
    cell: str | None,
    *,
    confirmed: str,
    scanned: bool,
) -> FieldBinding:
    if cell is None:
        if confirmed:
            return ok(path, confirmed)
        return not_found(path, "its column of the line is empty")
    printed = _printed(key, cell)
    if value == printed:
        return ok(path, "in its column")
    if isinstance(value, str):
        read, shown = squeezed(value), squeezed(cell)
        if read == shown:
            return not_found(path, f"spaced differently on the page: {cell}")
        allowed = max(len(shown) // CHARACTERS_PER_ERROR, 1)
        if read not in shown and Levenshtein.distance(read, shown) <= allowed:
            return not_found(path, f"the column reads {cell}")
    if confirmed and scanned:
        if Levenshtein.distance(_digits(value), _digits(printed)) <= 1:
            return ok(path, f"{confirmed}; the scan reads {cell}")
        return conflict(path, f"{confirmed}, but the column reads {cell}")
    return wrong(path, f"the column has {cell}")


def _rates_by_base(page: InvoiceDoc) -> set[Decimal]:
    """The rates whose lines, with the charges and allowances, add up to the base of their VAT
    row: no line of them can have another rate."""
    found: set[Decimal] = set()
    for row in page.vat_table:
        rate, base = row.rate.value, row.base.value
        if rate is None or base is None:
            continue
        total = sum(
            (line.net.value or Decimal(0) for line in page.lines if line.vat_rate.value == rate),
            Decimal(0),
        )
        for a in page.adjustments:
            if a.vat_rate.value == rate:
                total += (a.amount.value or Decimal(0)) * (1 if a.kind == "charge" else -1)
        if total == base:
            found.add(rate)
    return found


def line_bindings(
    sheet: Sheet, table: Table, page: InvoiceDoc, xml: InvoiceDoc | None
) -> list[FieldBinding]:
    rows = table.rows
    found: list[FieldBinding] = []
    places = _align(page.lines, rows)
    skipped = sorted(set(range(len(rows))) - set(places))
    rates = _rates_by_base(page)
    for i, (line, place) in enumerate(zip(page.lines, places, strict=True)):
        other = xml.lines[i] if xml and i < len(xml.lines) else None
        shifted = bool(skipped) and place is not None and place > skipped[0]
        for key in type(line).model_fields:
            path, value = f"lines.{i}.{key}", _value(line, key)
            cell = rows[place].cells.get(key) if place is not None else None
            if value is None:
                if key in _WANTED and cell is not None:
                    found.append(not_found(path, f"the column shows {cell}"))
                elif key in _FACTORS and all(_value(line, k) is not None for k in _FACTORS - {key}):
                    found.append(not_found(path, "the other two amounts of the line were read"))
                continue
            confirmed = ""
            if other is not None and value == _value(other, key):
                confirmed = "equals the XML"
            elif key in ("quantity", "unit_price", "net") and adds_up(line):
                confirmed = "quantity times price gives the net amount"
            elif key == "vat_rate" and value in rates:
                confirmed = "the lines of this rate add up to its base"
            if key == "unit" or (key == "description" and line.article.value is not None):
                # A flag holds the invoice, so what no check reads is not disputed.
                found.append(ok(path, "not judged: no check reads it"))
            elif shifted:
                found.append(wrong(path, "an earlier row of the table was not read"))
            elif place is None and rows:
                found.append(
                    ok(path, confirmed) if confirmed else not_found(path, "no such row on the page")
                )
            elif place is None:
                found.append(
                    ok(path, confirmed or "on the page, no table header to judge by")
                    if confirmed or key not in _NUMBERS
                    else not_found(path, "no table header and no equation")
                )
            else:
                found.append(
                    _judge(path, key, value, cell, confirmed=confirmed, scanned=sheet.scanned)
                )
    for position, j in enumerate(skipped):
        for key in _WANTED:
            if key in rows[j].cells:
                path = f"lines.{len(page.lines) + position}.{key}"
                found.append(not_found(path, "a row of the table was not read"))
    return found
