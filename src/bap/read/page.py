"""The words on the pages of a PDF: from the text layer, or by OCR for a page without one.

Attachments are never opened here, so nothing from an embedded XML can reach a page reader.
"""

# pypdfium2 and parts of RapidOCR have no types. This module is the only place that calls them.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportArgumentType=false

import io
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from statistics import median

import pypdfium2 as pdfium
from pydantic import TypeAdapter
from rapidocr import RapidOCR

from bap.contracts import EvidenceSource

# Long side of an A4 page at this scale: 1978 px. RapidOCR shrinks anything above 2000.
OCR_SCALE = 2.35


@dataclass(frozen=True)
class Word:
    """A word and its box in PDF points, origin at the top left of the page."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(frozen=True)
class Page:
    width: float
    height: float
    source: EvidenceSource
    lines: tuple[tuple[Word, ...], ...]
    """Visual lines from top to bottom, the words of each from left to right."""


def page_words(content: bytes) -> tuple[Page, ...]:
    document = pdfium.PdfDocument(content)
    try:
        return tuple(_read(document[i]) for i in range(len(document)))
    finally:
        document.close()


def page_images(content: bytes, long_edge: int) -> tuple[bytes, ...]:
    """Each page as a JPEG whose long side has ``long_edge`` pixels."""
    document = pdfium.PdfDocument(content)
    try:
        return tuple(_jpeg(document[i], long_edge) for i in range(len(document)))
    finally:
        document.close()


def _jpeg(page: pdfium.PdfPage, long_edge: int) -> bytes:
    image = page.render(scale=long_edge / max(page.get_size())).to_pil()
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=90)
    return buffer.getvalue()


def _read(page: pdfium.PdfPage) -> Page:
    width, height = page.get_size()
    words = _text_layer(page, height)
    if words:
        return Page(width, height, EvidenceSource.PDF_TEXT, group_lines(words, slope=0.0))
    words, slope = _ocr(page)
    return Page(width, height, EvidenceSource.PAGE_IMAGE, group_lines(words, slope))


def _printable(text: str) -> str:
    """Without NUL and other control characters, which the database does not take."""
    return "".join(char for char in text if char.isprintable())


def _text_layer(page: pdfium.PdfPage, height: float) -> list[Word]:
    """Runs of characters that sit next to each other on one baseline."""
    text = page.get_textpage()
    words: list[Word] = []
    run: list[Word] = []

    def close() -> None:
        if run:
            words.append(_join(run, ""))
            run.clear()

    for i in range(text.count_chars()):
        char = text.get_text_range(i, 1)
        if not char.strip():
            close()
            continue
        if not char.isprintable():
            continue
        left, bottom, right, top = text.get_charbox(i, loose=True)
        box = Word(char, left, height - top, right, height - bottom)
        if run:
            last, size = run[-1], box.y1 - box.y0
            gap = box.x0 - last.x1
            if abs(box.y1 - last.y1) > 0.3 * size or not -0.5 * size < gap < 0.25 * size:
                close()
        run.append(box)
    close()
    return words


def _join(words: Sequence[Word], separator: str) -> Word:
    return Word(
        separator.join(w.text for w in words),
        min(w.x0 for w in words),
        min(w.y0 for w in words),
        max(w.x1 for w in words),
        max(w.y1 for w in words),
    )


def group_lines(words: Sequence[Word], slope: float) -> tuple[tuple[Word, ...], ...]:
    """Words that share a baseline, after taking out the tilt ``slope`` of a scan."""
    if not words:
        return ()
    size = median(w.y1 - w.y0 for w in words)

    def level(word: Word) -> float:
        return (word.y0 + word.y1) / 2 - slope * (word.x0 + word.x1) / 2

    lines: list[list[Word]] = []
    last = -math.inf
    for word in sorted(words, key=level):
        if level(word) - last > 0.5 * size:
            lines.append([])
        lines[-1].append(word)
        last = level(word)
    return tuple(tuple(sorted(line, key=lambda w: w.x0)) for line in lines)


type _Quad = list[tuple[float, float]]
_OCR_LINES = TypeAdapter(list[list[tuple[str, float, _Quad]]])


@cache
def _engine() -> RapidOCR:
    # The models are part of the wheel, so nothing is downloaded at run time.
    logging.getLogger("RapidOCR").setLevel(logging.ERROR)
    return RapidOCR(params={"Global.log_level": "error"})


def _ocr(page: pdfium.PdfPage) -> tuple[list[Word], float]:
    """The words of the rendered page and the slope of its lines of text."""
    scale = OCR_SCALE
    image = page.render(scale=scale).to_numpy()
    raw = getattr(_engine()(image, return_word_box=True), "word_results", ())
    # A page on which nothing was found has one placeholder line without a box.
    lines = _OCR_LINES.validate_python([[w for w in line if w[2] is not None] for line in raw])
    words: list[Word] = []
    slopes: list[float] = []
    for line in lines:
        for text, _, quad in line:
            xs, ys = [x / scale for x, _ in quad], [y / scale for _, y in quad]
            if clean := _printable(text).strip():
                words.append(Word(clean, min(xs), min(ys), max(xs), max(ys)))
        if len(line) > 1:
            (first, second), (third, fourth) = line[0][2][:2], line[-1][2][:2]
            run = (third[0] + fourth[0] - first[0] - second[0]) / 2
            if run > 100 * scale:
                slopes.append((third[1] + fourth[1] - first[1] - second[1]) / 2 / run)
    return words, median(slopes) if slopes else 0.0
