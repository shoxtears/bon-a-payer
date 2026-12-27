"""The headings of a document, and what stands beside them: where it says what it is.

Only the words of the page are read, so no model is asked. What the headings mean is for the
check ``document_type``.
"""

import re
import unicodedata
from collections.abc import Sequence
from statistics import median

from rapidfuzz.distance import Levenshtein

from bap.contracts import BBox, Evidence, Field
from bap.match import normalise
from bap.read.page import Page
from bap.verify.page import LABEL, Line, Segment, Sheet, label_kind

# A heading is printed this much taller than the text of its page. The smallest title on a scan
# of dev reaches 1.35; a body line of a scan stays mostly below it.
_LARGER = 1.35
# What stands this many heading heights above or below a heading stands beside it, and on the
# same line what is at most this many heading heights away.
# A subtitle is set closer than the address block that may stand above a centred title.
_NEAR, _ACROSS = 0.6, 3.0
# A value beside a label: numbers, dates, amounts and the codes that carry them. Atomic, so that a
# long run of digits cannot make the match go back and forth.
_VALUE = re.compile(
    r"(?i)(?>[\s:.,;/()#%€$£+\u2013-]|n°|eur\b|[a-z]{0,4}[-/.]?\d[\w/.-]*|[a-z]{1,4}(?=[\s-]+\d)"
    r"|janvier|février|mars|avril|mai|juin|juillet|août|septembre|octobre|novembre|décembre"
    r"|january|february|march|april|june|july|august|september|october|november|december|may)*+"
)


def _stated(text: str, larger: bool) -> bool:
    """Whether the segment is labels and their values, or values alone."""
    rest = unicodedata.normalize("NFKC", text).strip()
    valued = any(c.isdigit() for c in rest)
    while found := LABEL.match(rest):
        # A large "Facture n° 12" is a title, and a large "Bon de livraison" without a number a
        # heading. Both are shown to the check.
        kind = label_kind(found)
        if larger and (kind == "number" or (kind in ("delivery_note", "order") and not valued)):
            return False
        rest = rest[found.end() :].lstrip()
        value = _VALUE.match(rest)
        rest = rest[value.end() if value else 0 :]
    return _VALUE.fullmatch(rest) is not None


def _named(text: str, names: Sequence[list[str]]) -> bool:
    """Whether every word is of one party's name. A scan may get a character wrong, or lose the
    space between two words."""
    words = normalise.description(text).split()
    if words and any("".join(words) == "".join(name) for name in names):
        return True
    return bool(words) and any(
        all(
            word in name
            or (len(word) > 3 and any(Levenshtein.distance(word, n) <= 1 for n in name))
            for word in words
        )
        for name in names
    )


def _height(segment: Segment) -> float:
    return median(w.y1 - w.y0 for w in segment.words)


def headings(pages: Sequence[Page], parties: Sequence[str]) -> Field[str]:
    """Every large text that is no party's name and no stated value, with what stands on its
    line or right above or below it and is neither. One text per line, in reading order."""
    sheet = Sheet(pages)
    segments = [(line, segment) for line in sheet.lines for segment in line.segments()]
    if not segments:
        return Field[str]()
    names = [normalise.description(name).split() for name in parties]
    body = {
        number: median(w.y1 - w.y0 for line in page.lines for w in line)
        for number, page in enumerate(pages, 1)
        if page.lines
    }

    def open_(line: Line, segment: Segment) -> bool:
        larger = _height(segment) >= _LARGER * body[line.page]
        return not (_named(segment.text, names) or _stated(segment.text, larger))

    large = [
        (line, segment)
        for line, segment in segments
        if _height(segment) >= _LARGER * body[line.page] and open_(line, segment)
    ]

    def beside(line: Line, segment: Segment) -> bool:
        top = min(w.y0 for w in segment.words)
        bottom = max(w.y1 for w in segment.words)
        for head_line, head in large:
            if line.page != head_line.page:
                continue
            gap = _NEAR * _height(head)
            above = min(w.y0 for w in head.words) - bottom
            below = top - max(w.y1 for w in head.words)
            across = max(segment.x0 - head.x1, head.x0 - segment.x1)
            if line is head_line:
                if across < _ACROSS * _height(head):
                    return True
            elif above < gap and below < gap and across < 0:
                return True
        return False

    found = [(line, s) for line, s in segments if beside(line, s) and open_(line, s)]
    if not found:
        return Field[str]()
    evidence = tuple(
        Evidence(
            source=pages[line.page - 1].source,
            text=s.text,
            page=line.page,
            bbox=BBox(
                x0=s.x0,
                y0=min(w.y0 for w in s.words),
                x1=s.x1,
                y1=max(w.y1 for w in s.words),
            ),
        )
        for line, s in found
    )
    return Field[str](value="\n".join(e.text for e in evidence), evidence=evidence)
