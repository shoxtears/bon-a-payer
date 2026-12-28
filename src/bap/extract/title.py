"""The headings of a document, and what stands beside them: where it says what it is.

Only the words of the page are read, so no model is asked. What the headings mean is for the
check ``document_type``.
"""

import re
import unicodedata
from collections.abc import Sequence
from statistics import median

from rapidfuzz.distance import Levenshtein

from bap.contracts import BBox, Evidence, EvidenceSource, Field
from bap.match import normalise
from bap.match.kind import DATE
from bap.read.page import Page
from bap.verify.page import LABEL, Line, Segment, Sheet, label_kind

# A heading is printed this much taller than the text of the document. The smallest title on a scan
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
# In large text a letter beside a digit is no value: "2026-AVOIR", "ACPT 30 %".
_LARGE_VALUE = re.compile(rf"(?i)(?>{DATE}|[\s:.,;/()#%€$£+\u2013-]|\d|n°|eur\b)*+")


# What follows one of these labels is a code with letters in it, in any size.
_CODED = ("customer", "siren", "siret", "vat_id", "iban")


def _stated(text: str, larger: bool) -> bool:
    """Whether the segment is labels and their values, or values alone."""
    rest = unicodedata.normalize("NFKC", text).strip()
    pattern = _LARGE_VALUE if larger else _VALUE
    while found := LABEL.match(rest):
        # A large "Facture n° 12" is a title, and a large "Bon de livraison" a heading, with or
        # without a number. Both are shown to the check.
        kind = label_kind(found)
        if larger and kind in ("number", "delivery_note", "order"):
            return False
        rest = rest[found.end() :].lstrip()
        value = (_VALUE if kind in _CODED else pattern).match(rest)
        rest = rest[value.end() if value else 0 :]
    return pattern.fullmatch(rest) is not None


def _named(text: str, parties: Sequence[str], scanned: bool) -> bool:
    """Whether the segment is a party's name: every word of it, with or without its legal form,
    or legal forms of it alone. Only a scan may get a character wrong."""
    words = normalise.description(text).split()

    def same(a: str, b: str) -> bool:
        return a == b or (scanned and len(a) > 3 and Levenshtein.distance(a, b) <= 1)

    for party in parties:
        name = normalise.description(party).split()
        core = normalise.company_name(party).split()
        if not words or not core:
            continue
        # A scan can lose the space between two words.
        if "".join(words) in ("".join(name), "".join(core)):
            return True
        legal = all(w in name and w in normalise.LEGAL_FORMS for w in words)
        inside = all(any(same(w, n) for n in name) for w in words)
        if legal or (inside and all(any(same(w, c) for w in words) for c in core)):
            return True
    return False


def _height(segment: Segment) -> float:
    """Of its tallest word: a large word is large with small text beside it."""
    return max(w.y1 - w.y0 for w in segment.words)


def headings(pages: Sequence[Page], parties: Sequence[str]) -> Field[str]:
    """Every large text that is no party's name and no stated value, with what stands on its
    line or right above or below it and is neither. One text per line, in reading order."""
    sheet = Sheet(pages)
    segments = [(line, segment) for line in sheet.lines for segment in line.segments()]
    if not segments:
        return Field[str]()
    # Over all pages: a page that holds only large text has no usual size of its own.
    body = median(w.y1 - w.y0 for page in pages for line in page.lines for w in line)

    def named(line: Line, segment: Segment) -> bool:
        """Alone, or with the line above or below it, over which a long name wraps."""
        scanned = pages[line.page - 1].source is EvidenceSource.PAGE_IMAGE
        if _named(segment.text, parties, scanned):
            return True
        for other_line, other in segments:
            if other_line is line or other_line.page != line.page:
                continue
            upper, lower = sorted((segment, other), key=lambda s: min(w.y0 for w in s.words))
            gap = min(w.y0 for w in lower.words) - max(w.y1 for w in upper.words)
            stacked = gap < _NEAR * _height(segment) and max(upper.x0, lower.x0) < min(
                upper.x1, lower.x1
            )
            if stacked and _named(f"{upper.text} {lower.text}", parties, scanned):
                return True
        return False

    def open_(line: Line, segment: Segment) -> bool:
        larger = _height(segment) >= _LARGER * body
        return not (named(line, segment) or _stated(segment.text, larger))

    large = [
        (line, segment)
        for line, segment in segments
        if _height(segment) >= _LARGER * body and open_(line, segment)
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
