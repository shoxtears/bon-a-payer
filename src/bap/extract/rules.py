"""The arm without a model: labels and geometry on the page words.

It knows the usual labels of a French invoice, reads a value to the right of its label or under
it, and reads the line table by the columns of its header.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from bap.extract import printed
from bap.extract.arms import PageReading, Words
from bap.extract.build import build
from bap.read.page import Page, Word, page_words

_NUMBER = r"-?\d{1,3}(?:[ .]\d{3})+(?:,\d+)?|-?\d+(?:[.,]\d+)?"
_AMOUNT = re.compile(rf"(?:{_NUMBER})(?:\s?(?:€|EUR|%))?")

_NUMBER_LABEL = (
    r"n[°o]\s*(?:de\s+)?facture|facture\s*(?:n[°o]|:)"
    r"|r[ée]f\.\s*facture|pi[èe]ce\s*n[°o]|^num[ée]ro"
)
_DATE_LABEL = r"date\s+d.[ée]mission|[ée]mise?\s+le|(?<!\w)date(?!\w)"
_ORDER_LABEL = r"nos\s+r[ée]f[ée]rences\s+de\s+commande|(?:bon\s+de\s+|votre\s+)?commande"
_OTHER_LABEL = r"bon\s+de\s+livraison|[ée]ch[ée]ance|livr[ée]\s+le|n[°o]\s*client"
_NET_LABEL = r"total\s+(?:net\s+)?h\.?t\.?|montant\s+(?:total|net)\s+ht|base\s+totale\s+ht|^h\.t\."
_TAX_LABEL = r"total\s+tva|montant\s+tva\s+total|^t\.v\.a\."
_GROSS_LABEL = (
    r"total\s+ttc|montant\s+ttc|net\s+[àa]\s+payer(?:\s+ttc)?|montant\s+[àa]\s+payer"
    r"|total\s+[àa]\s+r[ée]gler|^t\.t\.c\."
)
_ADJUSTMENT = re.compile(
    r"(?i)^(emballage|frais de port|port|remise[^()%]*?|escompte)\s*"
    r"(?:\(TVA\s*([\d,.]+\s*%)\))?(?=\s|$)"
)
_LABELS = re.compile(
    "(?i)"
    + "|".join(
        (
            _NUMBER_LABEL,
            _DATE_LABEL,
            _ORDER_LABEL,
            _OTHER_LABEL,
            _NET_LABEL,
            _TAX_LABEL,
            _GROSS_LABEL,
        )
    )
)
# The words of a table header, by the column they name.
_HEADERS = {
    "a": r"r[ée]f\.?|article",
    "d": r"d[ée]signation|nature|description",
    "q": r"qt[ée]\.?|quantit[ée]",
    "u": r"unit[ée]",
    "p": r"p\.?u\.?(?:ht|net)?|prix",
    "v": r"tva",
    "o": r"commande",
    "t": r"(?:montant|total|net)(?:ht)?",
}
_LEFT = ("a", "d", "u", "o")
_END_OF_TABLE = re.compile(
    r"(?i)^(tva\s|base|total|montant|h\.t\.|iban|emballage|frais|remise|net\s)"
)


@dataclass(frozen=True)
class Segment:
    """Words of one line that belong together: no wide gap between them."""

    text: str
    words: tuple[Word, ...]

    @property
    def x0(self) -> float:
        return self.words[0].x0

    @property
    def x1(self) -> float:
        return self.words[-1].x1


def _segments(line: Sequence[Word]) -> list[Segment]:
    groups: list[list[Word]] = []
    for word in line:
        height = word.y1 - word.y0
        if not groups or word.x0 - groups[-1][-1].x1 > 0.9 * height:
            groups.append([])
        groups[-1].append(word)
    return [Segment(" ".join(w.text for w in g), tuple(g)) for g in groups]


class _Document:
    def __init__(self, pages: Sequence[Page]) -> None:
        self.lines = [_segments(line) for page in pages for line in page.lines]

    def beside_or_below(self, label: str, pattern: str, *, last: bool = False) -> str:
        """The first ``pattern`` after ``label``: in the same segment, in the next one on the
        line, or under the label. ``last`` starts from the end, where the totals are."""
        numbered = list(enumerate(self.lines))
        for number, line in reversed(numbered) if last else numbered:
            for position, segment in enumerate(line):
                found = re.search(f"(?i)(?:{label})", segment.text)
                if not found:
                    continue
                rest = segment.text[found.end() :].lstrip(" :.-")
                if value := re.match(pattern, rest):
                    return value[0]
                if rest:
                    continue
                for right in line[position + 1 :]:
                    if _LABELS.search(right.text):
                        break
                    if value := re.match(pattern, right.text.lstrip(": ")):
                        return value[0]
                for below in self.lines[number + 1 : number + 3]:
                    for other in below:
                        overlaps = other.x0 < segment.x1 and other.x1 > segment.x0
                        if overlaps and (value := re.match(pattern, other.text)):
                            return value[0]
        return ""


def _tokens(line: Sequence[Word]) -> list[Segment]:
    """Words of a table row, keeping the parts of one amount together."""
    tokens: list[list[Word]] = []
    for word in line:
        if tokens:
            last = tokens[-1][-1]
            close = word.x0 - last.x1 < 0.8 * (word.y1 - word.y0)
            suffix = word.text in ("€", "EUR", "%") and re.search(r"\d$", last.text)
            thousands = re.fullmatch(r"\d{1,3}", last.text) and re.fullmatch(
                r"\d{3}(?:,\d+)?€?", word.text
            )
            if close and (suffix or thousands):
                tokens[-1].append(word)
                continue
        tokens.append([word])
    return [Segment(" ".join(w.text for w in t), tuple(t)) for t in tokens]


def _columns(line: Sequence[Word]) -> dict[str, tuple[float, float]]:
    """The extent of each header of a table, or nothing when the line is not a header."""
    columns: dict[str, tuple[float, float]] = {}
    previous = ""
    for word in line:
        name = next((n for n, p in _HEADERS.items() if re.fullmatch(f"(?i)(?:{p})", word.text)), "")
        if previous == "p" and word.text.upper() in ("HT", "NET"):
            columns["p"] = (columns["p"][0], word.x1)
        elif previous == "t" and word.text.upper() in ("HT", "LIGNE"):
            columns["t"] = (columns["t"][0], word.x1)
        elif name and name not in columns:
            columns[name] = (word.x0, word.x1)
            previous = name
    return columns if {"d", "q"} <= columns.keys() else {}


def _column(token: Segment, columns: dict[str, tuple[float, float]]) -> str:
    height = token.words[0].y1 - token.words[0].y0
    numeric = _AMOUNT.fullmatch(token.text) is not None
    # An article code can look like a number ("39.362"), but it has no comma and no sign.
    measure = numeric and re.search(r"[,€%]|EUR", token.text) is not None

    def distance(name: str) -> float:
        x0, x1 = columns[name]
        ends = [abs((token.x0 + token.x1) - (x0 + x1)) / 2]
        ends.append(abs(token.x0 - x0) if name in _LEFT else abs(token.x1 - x1))
        return min(ends)

    candidates = [n for n in columns if n != "d" and not (numeric and n == "u")]
    if measure:
        candidates = [n for n in candidates if n != "a"]
    best = min(candidates, key=distance)
    if distance(best) < 2.5 * height:
        return best
    return "d"


def _table(pages: Sequence[Page]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for page in pages:
        columns: dict[str, tuple[float, float]] = {}
        for line in page.lines:
            if header := _columns(line):
                columns = header
                continue
            if not columns:
                continue
            text = " ".join(w.text for w in line)
            if _END_OF_TABLE.match(text) or _ADJUSTMENT.match(text):
                columns = {}
                continue
            if re.fullmatch(r"(?i)(ht|ligne|unitaire|\s)+", text):
                continue
            if (code := re.match(r"(?i)r[ée]f\.\s+(\S+)$", text)) and rows:
                rows[-1]["a"] = code[1]
                continue
            cells: dict[str, list[str]] = {}
            for token in _tokens(line):
                cells.setdefault(_column(token, columns), []).append(token.text)
            row = {name: " ".join(parts) for name, parts in cells.items()}
            if "q" in row and ("t" in row or "p" in row):
                rows.append(row)
            elif rows and set(row) == {"d"} and line[0].x0 >= columns["d"][0] - 2:
                rows[-1]["d"] = f"{rows[-1]['d']} {row['d']}"
    return rows


def _vat_rows(document: _Document) -> list[printed.VatRow]:
    rows: list[printed.VatRow] = []
    header: Segment | None = None
    for line in document.lines:
        text = " ".join(s.text for s in line)
        short = re.match(rf"(?i)TVA\s+((?:{_NUMBER})\s*%)\s*/\s*(\S+(?:\s€)?)\s+(.+)$", text)
        if short:
            rows.append(printed.VatRow(r=short[1], b=short[2], t=short[3]))
            continue
        base = next((s for s in line if re.fullmatch(r"(?i)base(\s+ht)?", s.text)), None)
        if base and re.search(r"(?i)tva", text):
            header = base
            continue
        if header is None:
            continue
        rate = next(
            (s for s in line if "%" in s.text and s.x1 < header.x1 and _AMOUNT.match(s.text)), None
        )
        if rate:
            after = [s for s in line if s.x0 > rate.x1 and _AMOUNT.fullmatch(s.text)]
            # "5,5 %" and the base are one segment when the columns are narrow.
            if len(after) >= 2:
                percent = _AMOUNT.match(rate.text)
                rows.append(
                    printed.VatRow(
                        r=percent[0] if percent else "", b=after[0].text, t=after[1].text
                    )
                )
    return rows


def _party(lines: Sequence[str]) -> dict[str, str]:
    text = "\n".join(lines)
    patterns = {
        "siren": r"SIREN\s*:?\s*(\d{9})",
        "siret": r"SIRET\s*:?\s*(\d{14})",
        "vat": r"TVA\s*:\s*([A-Z]{2}[0-9A-Z]{8,13})",
    }
    return {
        key: found[1] if (found := re.search(pattern, text)) else ""
        for key, pattern in patterns.items()
    }


def _parties(document: _Document) -> tuple[printed.Party, printed.Party]:
    """Supplier and buyer. The buyer is the block under "Facturé à"; the supplier's name opens
    the footer, before the address."""
    buyer_lines: list[str] = []
    buyer_at: tuple[int, float] | None = None
    supplier_lines: list[str] = []
    footer_name = ""
    for number, line in enumerate(document.lines):
        for segment in line:
            if re.fullmatch(r"(?i)factur[ée]\s*[àa]", segment.text):
                buyer_at = (number, segment.x0)
                continue
            if buyer_at and number - buyer_at[0] <= 7 and abs(segment.x0 - buyer_at[1]) < 6:
                buyer_lines.append(segment.text)
            else:
                supplier_lines.append(segment.text)
            if not footer_name and (found := re.match(r"([^,]+), .+, \d{5} ", segment.text)):
                footer_name = found[1]
    buyer = _party(buyer_lines)
    name = buyer_lines[0] if buyer_lines else ""
    return (
        printed.Party(n=footer_name, **_party(supplier_lines)),
        printed.Party(n=name, **buyer),
    )


def read_printed(pages: Sequence[Page]) -> printed.Printed:
    document = _Document(pages)
    text = "\n".join(" ".join(s.text for s in line) for line in document.lines)
    identifier = r"(?:[A-Z]{1,4} )?(?=[\w/.-]*\d)[\w/.-]*\w(?: \d+)*"
    day = r"\d{1,4}[./-]\d{1,2}[./-]\d{2,4}|\d{1,2}(?:er)?\s+[^\W\d]+\.?\s+\d{2,4}"
    orders = document.beside_or_below(_ORDER_LABEL, r"(?=[\w/.-]*\d)[\w/.-]+(?:,\s*[\w/.-]+)*")
    supplier, buyer = _parties(document)
    rows = _table(pages)
    on_lines = [row.get("o", "") for row in rows]
    amount = rf"(?:-\s?)?{_AMOUNT.pattern}"
    currency = re.search(r"€|\bEUR\b|\beuros\b", text)
    adjustments: list[printed.Adjustment] = []
    for line in document.lines:
        for segment in line:
            if not (found := _ADJUSTMENT.match(segment.text)):
                continue
            label = found[1].strip()
            value = segment.text[found.end() :].strip() or document.beside_or_below(
                re.escape(segment.text), amount
            )
            if re.match(amount, value):
                kind = "allowance" if label.lower().startswith(("remise", "escompte")) else "charge"
                adjustments.append(printed.Adjustment(k=kind, l=label, a=value, v=found[2] or ""))
    return printed.Printed(
        no=document.beside_or_below(_NUMBER_LABEL, identifier),
        date=document.beside_or_below(_DATE_LABEL, day),
        cur=currency[0] if currency else "",
        s=supplier,
        b=buyer,
        po=[n for n in re.split(r",\s*", orders) if n] + [n for n in on_lines if n],
        l=[
            printed.Line(
                **{key: row.get(key, "") for key in ("a", "d", "q", "u", "p", "v", "t", "o")}
            )
            for row in rows
        ],
        adj=adjustments,
        vt=_vat_rows(document),
        net=document.beside_or_below(_NET_LABEL, amount, last=True),
        tax=document.beside_or_below(_TAX_LABEL, amount, last=True),
        gross=document.beside_or_below(_GROSS_LABEL, amount, last=True),
        iban=re.findall(r"IBAN\s*:?\s*([A-Z]{2}\d{2}(?: ?[0-9A-Z]{2,4}){2,8})", text),
    )


@dataclass
class RulesArm:
    words: Words = page_words

    def extract(self, content: bytes) -> PageReading:
        pages = self.words(content)
        built = build(read_printed(pages), pages)
        return PageReading(built.doc, "ok", built.rejected, built.unreadable)
