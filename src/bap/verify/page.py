"""The page as visual lines, the labels printed on it, and the text that stands at a label."""

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from bap.contracts import BindingStatus, EvidenceSource, FieldBinding
from bap.extract import convert
from bap.extract.evidence import Words, squeezed
from bap.read.page import Page, Word

# The order matters: at one place the first label that matches wins, so "Date d'échéance" is a
# due date and "Date de commande" no order number.
_LABELS = (
    ("due", r"date\s+d.[ée]ch[ée]ance|[ée]ch[ée]ance|payable\s+(?:le|avant)|due\s+date"),
    ("delivery_note", r"bon\s+de\s+livraison|bordereau\s+de\s+livraison|delivery\s+note"),
    ("delivery_date", r"date\s+de\s+livraison|livr[ée]e?\s+le|delivery\s+date"),
    ("order_date", r"date\s+de\s+(?:la\s+)?commande"),
    ("customer", r"(?:n[°o]|code|r[ée]f\.)\s*(?:de\s+)?client|compte\s+client"),
    (
        "order",
        r"(?:nos\s+r[ée]f[ée]rences\s+de\s+|(?:votre|bon\s+de|n[°o]\s*de)\s+)?commandes?\b|n[°o]\s*cde\b"
        r"|order\s+(?:no|number)",
    ),
    (
        "number",
        r"n[°o]\s*(?:de\s+)?facture|facture\s*(?:n[°o]|num[ée]ro|:)"
        r"|r[ée]f(?:\.|[ée]rence)\s*(?:de\s+)?(?:la\s+)?facture|pi[èe]ce\s*n[°o]|^num[ée]ro"
        r"|invoice\s+(?:no|number)",
    ),
    ("gross", r"(?:(?:total|montant|net)(?:\s+[àa]\s+(?:payer|r[ée]gler))?\s*t\.?t\.?c\b\.?)"),
    ("gross", r"net\s+[àa]\s+payer|(?:total|montant)\s+[àa]\s+(?:payer|r[ée]gler)|^t\.t\.c\."),
    (
        "net",
        r"(?:montant\s+)?total\s+(?:net\s+)?h\.?t\b\.?|montant\s+(?:net|total)\s+h\.?t\b\.?"
        r"|base\s+totale\s+ht|total\s+hors\s+taxes?|^h\.t\.",
    ),
    (
        "vat",
        r"total\s+(?:de\s+la\s+)?t\.?v\.?a\b\.?|montant\s+(?:de\s+la\s+)?tva\s+total(?!\s*(?:net\s+)?h\.?t)",
    ),
    ("vat", r"tva\s+totale|^t\.v\.a\."),
    (
        "issue",
        r"date\s+d.[ée]mission|date\s+de\s+(?:la\s+)?factur(?:e|ation)|[ée]mise?\s+le"
        r"|invoice\s+date|\bdate\b",
    ),
    ("charge", r"frais\s+de\s+port|emballage|\bport\b|frais\s+de\s+transport"),
    ("allowance", r"(?<!pas d\u2019)(?<!pas d')(?:remise|escompte|rabais)\b"),
    ("siren", r"\bsiren\b"),
    ("siret", r"\bsiret\b"),
    ("vat_id", r"tva(?:\s+intracom\w*\.?)?\s*:"),
    ("iban", r"\biban\b"),
    ("billed_to", r"factur[ée]e?\s*[àa](?!\w|\s+régler)|bill(?:ed)?\s+to"),
    ("delivered_to", r"livr[ée]e?\s*[àa](?!\w)|adresse\s+de\s+livraison|ship\s+to"),
)
LABEL = re.compile(
    r"(?i)(?<!\w)(?:" + "|".join(f"(?P<k{i}>{p})" for i, (_, p) in enumerate(_LABELS)) + ")"
)
# A gap wider than this many line heights separates two columns.
_GAP = 0.9
NUMBER = r"-?\s?(?:\d{1,3}(?:[ .\u00a0\u202f]\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)"
_AMOUNT = re.compile(rf"({NUMBER})(?!\d)")
_DAY = re.compile(
    r"\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}"
    r"|\d{1,2}(?:er)?\s+[^\W\d]+\.?\s+\d{2,4}|[^\W\d]+\.?\s+\d{1,2},?\s+\d{4}"
)


@dataclass(frozen=True)
class Segment:
    """Words of one visual line with no wide gap between them."""

    words: tuple[Word, ...]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def x0(self) -> float:
        return self.words[0].x0

    @property
    def x1(self) -> float:
        return self.words[-1].x1


@dataclass(frozen=True)
class Line:
    page: int
    words: tuple[Word, ...]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def y0(self) -> float:
        return min(w.y0 for w in self.words)

    @property
    def height(self) -> float:
        return max(w.y1 - w.y0 for w in self.words)

    def segments(self) -> list[Segment]:
        groups: list[list[Word]] = []
        for word in self.words:
            if not groups or word.x0 - groups[-1][-1].x1 > _GAP * (word.y1 - word.y0):
                groups.append([])
            groups[-1].append(word)
        return [Segment(tuple(g)) for g in groups]


@dataclass(frozen=True)
class Label:
    kind: str
    line: int
    start: int
    """Characters of the line's text."""
    end: int
    x0: float
    x1: float


def _spans(line: Line) -> list[tuple[int, int, Word]]:
    spans: list[tuple[int, int, Word]] = []
    at = 0
    for word in line.words:
        spans.append((at, at + len(word.text), word))
        at += len(word.text) + 1
    return spans


def label_kind(found: re.Match[str]) -> str:
    """Which of the labels a match of ``LABEL`` is."""
    return _LABELS[int(str(found.lastgroup)[1:])][0]


class Sheet:
    def __init__(self, pages: Sequence[Page]) -> None:
        self.lines = [
            Line(number, words) for number, page in enumerate(pages, 1) for words in page.lines
        ]
        self.words = Words(pages)
        self.scanned = any(page.source is EvidenceSource.PAGE_IMAGE for page in pages)
        self.labels = [label for i in range(len(self.lines)) for label in self._labels(i)]
        self.table_lines: set[int] = set()
        """Lines that belong to the line table: their words are no labels of the header."""

    def _labels(self, i: int) -> Iterator[Label]:
        line = self.lines[i]
        spans = _spans(line)
        for found in LABEL.finditer(line.text):
            kind = label_kind(found)
            words = [w for a, b, w in spans if a < found.end() and b > found.start()]
            yield Label(kind, i, found.start(), found.end(), words[0].x0, words[-1].x1)

    def of(self, *kinds: str) -> list[Label]:
        return [c for c in self.labels if c.kind in kinds and c.line not in self.table_lines]

    def beside(self, label: Label) -> str:
        """The first text after a label: up to a column gap or the next label of the line."""
        line = self.lines[label.line]
        ends = [c.start for c in self.labels if c.line == label.line and c.start >= label.end]
        end = min(ends, default=len(line.text))
        cut = [
            replace(word, text=word.text[max(label.end - a, 0) : end - a])
            for a, b, word in _spans(line)
            if b > label.end and a < end
        ]
        rest = Line(line.page, tuple(w for w in cut if w.text))
        for segment in rest.segments() if rest.words else []:
            value = re.sub(r"^\s*\([^)]*\)", "", segment.text)
            if value := value.lstrip(" :.-\u2013/").rstrip(" -\u2013"):
                return value
        return ""

    def below(self, label: Label) -> str:
        """The first text under a label: for labels that head a column."""
        head = self.lines[label.line]
        for i in range(label.line + 1, min(label.line + 3, len(self.lines))):
            line = self.lines[i]
            if line.page != head.page or line.y0 - head.y0 > 3.5 * head.height:
                break
            for segment in line.segments():
                if segment.x0 < label.x1 and segment.x1 > label.x0:
                    return "" if LABEL.match(segment.text) else segment.text.lstrip(": ")
        return ""

    def at[T](self, labels: Sequence[Label], parse: Callable[[str], T | None]) -> list[T]:
        """The values that stand at these labels: beside each, else under it."""
        values: list[T] = []
        for label in labels:
            value = parse(self.beside(label))
            if value is None:
                value = parse(self.below(label))
            if value is not None:
                values.append(value)
        return values

    def amounts(self) -> set[Decimal]:
        """Every number that is printed somewhere."""
        found = (convert.number(m[1]) for line in self.lines for m in _AMOUNT.finditer(line.text))
        return {abs(n) for n in found if n is not None}

    def days(self) -> set[date]:
        found = (convert.day(m[0]) for line in self.lines for m in _DAY.finditer(line.text))
        return {d for d in found if d is not None}


def amount(text: str) -> Decimal | None:
    """The amount that ``text`` starts with, without its sign."""
    found = _AMOUNT.match(text)
    value = convert.number(found[1]) if found else None
    return None if value is None else abs(value)


def day(text: str) -> date | None:
    found = _DAY.match(text)
    return convert.day(found[0]) if found else None


def starts_with(text: str, value: str) -> bool:
    """Whether ``text`` begins with exactly ``value``, spaces aside."""
    target, at = squeezed(value).upper(), 0
    for i, char in enumerate(text):
        if char.isspace():
            continue
        if squeezed(char).upper() != target[at : at + 1]:
            return False
        at += 1
        if at == len(target):
            after = text[i + 1 : i + 2]
            return not after or after.isspace() or after in ",;)("
    return False


def binding(path: str, status: BindingStatus, detail: str) -> FieldBinding:
    return FieldBinding(path=path, status=status, detail=detail)


def ok(path: str, detail: str) -> FieldBinding:
    return binding(path, BindingStatus.OK, detail)


def wrong(path: str, detail: str) -> FieldBinding:
    return binding(path, BindingStatus.WRONG_FIELD, detail)


def not_found(path: str, detail: str) -> FieldBinding:
    return binding(path, BindingStatus.NOT_FOUND, detail)


def conflict(path: str, detail: str) -> FieldBinding:
    return binding(path, BindingStatus.CONFLICT, detail)
