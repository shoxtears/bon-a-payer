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
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache
from statistics import median

import numpy as np
import pypdfium2 as pdfium
from pydantic import TypeAdapter
from rapidocr import RapidOCR

from bap.contracts import EvidenceSource
from bap.read.xml import UnreadableInvoice

OCR_SCALE = 2.35
# The long side of an A4 page at OCR_SCALE. A larger page is scaled down to it, so that no page
# costs more memory than an A4 one. RapidOCR shrinks anything above 2000.
OCR_LONG_SIDE = 1979
# OCR takes two to five seconds a page, and a reading step of the workflow has five minutes.
MAX_PAGES = 30
# In points. A0 is 3,370 long.
MIN_PAGE_SIDE, MAX_PAGE_SIDE = 1, 5000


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


def check_pages(content: bytes) -> None:
    """Refuse a PDF with more pages, or a larger or smaller one, than any invoice has."""
    with _document(content):
        pass


@contextmanager
def _document(content: bytes) -> Generator[pdfium.PdfDocument]:
    """The opened PDF, after its pages passed the limits and before one is rendered."""
    document = pdfium.PdfDocument(content)
    try:
        if len(document) > MAX_PAGES:
            raise UnreadableInvoice(f"the PDF has {len(document)} pages, more than {MAX_PAGES}")
        for i in range(len(document)):
            sides = document.get_page_size(i)
            if min(sides) < MIN_PAGE_SIDE or max(sides) > MAX_PAGE_SIDE:
                raise UnreadableInvoice(
                    f"page {i + 1} is {sides[0]:g} x {sides[1]:g} pt, and a side must have "
                    f"{MIN_PAGE_SIDE} to {MAX_PAGE_SIDE} pt"
                )
        yield document
    finally:
        document.close()


def page_words(content: bytes) -> tuple[Page, ...]:
    with _document(content) as document:
        return tuple(_read(document[i]) for i in range(len(document)))


def page_images(content: bytes, long_edge: int) -> tuple[bytes, ...]:
    """Each page as a JPEG whose long side has ``long_edge`` pixels."""
    with _document(content) as document:
        return tuple(_jpeg(document[i], long_edge) for i in range(len(document)))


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
    # ONNX Runtime takes every core by default. Under load a scan then takes twice as long
    # as with four threads; the words and boxes are the same.
    threads = {"EngineConfig.onnxruntime.intra_op_num_threads": 4}
    return RapidOCR(params={"Global.log_level": "error", **threads})


def _ocr(page: pdfium.PdfPage) -> tuple[list[Word], float]:
    """The words of the rendered page and the slope of its lines of text."""
    scale = min(OCR_SCALE, OCR_LONG_SIDE / max(page.get_size()))
    image = page.render(scale=scale).to_numpy()
    # RapidOCR enlarges a narrow image by its short side, to gigabytes for a strip of a page.
    # White at the right or the bottom moves no word.
    height, width = image.shape[:2]
    short = max(height, width) // 4
    padding = ((0, max(short - height, 0)), (0, max(short - width, 0)), (0, 0))
    image = np.pad(image, padding, constant_values=255)
    raw = getattr(_engine()(image, return_word_box=True), "word_results", ())
    # A page on which nothing was found has one placeholder in the place of a line of words.
    found = [line for line in raw if line and isinstance(line[0], tuple | list)]
    lines = _OCR_LINES.validate_python([[w for w in line if w[2] is not None] for line in found])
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
