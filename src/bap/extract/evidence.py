"""Finding a printed value again among the words of the page."""

import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from rapidfuzz.distance import Levenshtein

from bap.contracts import EvidenceSource
from bap.read.page import Page, Word

# On a scan, a value may differ from the OCR text in at most one character in this many.
CHARACTERS_PER_ERROR = 5


@dataclass(frozen=True)
class Match:
    page: int
    """1-based."""
    source: EvidenceSource
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    distance: int


def squeezed(text: str) -> str:
    """Without spaces, and with one form for characters that look the same."""
    normal = unicodedata.normalize("NFKC", text).replace("\u2019", "'")
    return "".join(normal.split())


def _cut(word: str, i: int) -> bool:
    """Whether a value may start or end between ``word[i - 1]`` and ``word[i]``."""
    if i in (0, len(word)):
        return True
    before, after = word[i - 1], word[i]
    if before.isalnum() and after.isalnum():
        return False
    # Not inside a number: "5,5" holds neither "5" nor ",5".
    if before in ".," and after.isdigit() and i >= 2 and word[i - 2].isdigit():
        return False
    return not (after in ".," and before.isdigit() and i + 1 < len(word) and word[i + 1].isdigit())


# A value wraps inside its column at most this often: it then stands on three lines.
_WRAPS = 2


@dataclass(frozen=True)
class _Next:
    line: int
    position: int
    wraps: int


class _PageIndex:
    def __init__(self, number: int, page: Page) -> None:
        self.number = number
        self.page = page
        self.squeezed = [[squeezed(w.text) for w in line] for line in page.lines]

    def following(self, words: tuple[Word, ...], line: int, position: int) -> Iterator[_Next]:
        """The words that can continue a value: the next one on the line, or, for a value that
        wraps inside its column, one on the next line that starts or ends where this one does."""
        if position + 1 < len(self.page.lines[line]):
            yield _Next(line, position + 1, wraps=0)
        if line + 1 < len(self.page.lines):
            first, last = words[0], words[-1]
            height = last.y1 - last.y0
            for i, word in enumerate(self.page.lines[line + 1]):
                close = word.y0 - last.y1 < 1.5 * height
                aligned = abs(word.x0 - first.x0) < height or abs(word.x1 - last.x1) < height
                if close and aligned:
                    yield _Next(line + 1, i, wraps=1)


def _may_grow(text: str, target: str, allowed: int) -> bool:
    """Whether a longer text that starts with ``text`` can still be ``target``."""
    if len(text) >= len(target) + allowed:
        return False
    if not allowed:
        return target.startswith(text)
    lengths = range(max(len(text) - allowed, 0), min(len(text) + allowed, len(target)) + 1)
    return any(
        Levenshtein.distance(text, target[:n], score_cutoff=allowed) <= allowed for n in lengths
    )


def _from(
    index: _PageIndex, line: int, position: int, start: int, target: str, allowed: int
) -> Match | None:
    """The first match that begins at character ``start`` of one word."""
    word = index.page.lines[line][position]
    first = index.squeezed[line][position]
    stack: list[tuple[tuple[Word, ...], int, int, str, int]] = [
        ((word,), line, position, first[start:], 0)
    ]
    while stack:
        words, i, j, text, wraps = stack.pop()
        last = index.squeezed[i][j]
        before = len(text) - len(last) if len(words) > 1 else -start
        for end in range(1, len(last) + 1):
            span = text[: before + end]
            if before + end <= 0 or abs(len(span) - len(target)) > allowed:
                continue
            if not _cut(last, end):
                continue
            distance = Levenshtein.distance(target, span, score_cutoff=allowed)
            if distance <= allowed:
                return _match(index, words, span, distance)
        if _may_grow(text, target, allowed):
            for step in index.following(words, i, j):
                if wraps + step.wraps <= _WRAPS:
                    stack.append(
                        (
                            (*words, index.page.lines[step.line][step.position]),
                            step.line,
                            step.position,
                            text + index.squeezed[step.line][step.position],
                            wraps + step.wraps,
                        )
                    )
    return None


class Words:
    """The words of a document, ready to be searched."""

    def __init__(self, pages: Sequence[Page]) -> None:
        self._pages = [_PageIndex(number, page) for number, page in enumerate(pages, start=1)]

    def find(self, value: str) -> list[Match]:
        """Where ``value`` stands, in reading order: exactly, or, on scans only and when there
        is no exact place, with a few characters read differently."""
        target = squeezed(value)
        if not target:
            return []
        exact = [m for page in self._pages for m in _search(page, target, 0)]
        if exact:
            return exact
        allowed = len(target) // CHARACTERS_PER_ERROR
        near = [
            match
            for page in self._pages
            if page.page.source is EvidenceSource.PAGE_IMAGE and allowed
            for match in _search(page, target, allowed)
        ]
        best = min((m.distance for m in near), default=0)
        return [m for m in near if m.distance == best]


def _rest_of_a_number(words: Sequence[Word], position: int) -> bool:
    """Whether this word is what follows the space in an amount such as "1 234,56": up to three
    digits stand before it, closer than a column gap."""
    if not position:
        return False
    before, word = words[position - 1], words[position]
    return (
        word.x0 - before.x1 < 0.5 * (word.y1 - word.y0)
        and re.fullmatch(r"[-+(€$£]?\d{1,3}", before.text) is not None
        and re.fullmatch(r"\d{3}(?:[.,]\d+)?\D*", word.text) is not None
    )


def _search(index: _PageIndex, target: str, allowed: int) -> Iterator[Match]:
    for line, words in enumerate(index.squeezed):
        for position, word in enumerate(words):
            skipped = _rest_of_a_number(index.page.lines[line], position)
            for start in range(int(skipped), len(word)):
                if _cut(word, start) and (
                    match := _from(index, line, position, start, target, allowed)
                ):
                    yield match
                    break


def _match(index: _PageIndex, words: tuple[Word, ...], span: str, distance: int) -> Match:
    return Match(
        page=index.number,
        source=index.page.source,
        # The words as they stand on the page, cut down to the matched characters.
        text=_printed(" ".join(w.text for w in words), span),
        x0=min(w.x0 for w in words),
        y0=min(w.y0 for w in words),
        x1=max(w.x1 for w in words),
        y1=max(w.y1 for w in words),
        distance=distance,
    )


def _printed(text: str, span: str) -> str:
    """The part of ``text``, spaces and all, whose characters without spaces are ``span``."""
    places = [i for i, char in enumerate(text) if not char.isspace()]
    bare = squeezed(text)
    start = bare.find(span)
    if start < 0 or len(bare) != len(places):
        return text
    return text[places[start] : places[start + len(span) - 1] + 1]
