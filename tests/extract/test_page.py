# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownLambdaType=false
# reportlab, pypdf and RapidOCR come without types.
import io
import unicodedata

import numpy as np
import pytest
from pypdf import PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from bap.contracts import EvidenceSource
from bap.read import page


def pdf(*texts: tuple[float, float, str]) -> bytes:
    buffer = io.BytesIO()
    sheet = canvas.Canvas(buffer, pagesize=(300, 200), invariant=True)
    for x, y, text in texts:
        sheet.drawString(x, y, text)
    sheet.showPage()
    sheet.save()
    return buffer.getvalue()


def test_words_and_boxes_of_a_small_pdf() -> None:
    [only] = page.page_words(pdf((20, 150, "Total HT"), (200, 150, "12,50 EUR"), (20, 100, "IBAN")))

    assert (only.width, only.height, only.source) == (300, 200, EvidenceSource.PDF_TEXT)
    assert [[w.text for w in line] for line in only.lines] == [
        ["Total", "HT", "12,50", "EUR"],
        ["IBAN"],
    ]
    first = only.lines[0][0]
    assert first.x0 == pytest.approx(20, abs=0.5)
    assert first.y0 < 200 - 150 < first.y1 + 1
    assert first.x1 < only.lines[0][1].x0


def printable(pages: tuple[page.Page, ...]) -> bool:
    return not any(
        unicodedata.category(c) == "Cc"
        for p in pages
        for line in p.lines
        for w in line
        for c in w.text
    )


def test_control_characters_are_not_in_the_words_of_a_text_layer() -> None:
    assert printable(page.page_words(pdf((20, 150, "AB\x00CD \x07EF"))))


class Output:
    word_results = ((("12\x00,50", 0.9, [[0, 0], [90, 0], [90, 20], [0, 20]]),),)


def test_control_characters_are_not_in_the_words_from_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page, "_engine", lambda: lambda image, return_word_box: Output())

    pages = page.page_words(pdf())

    assert [w.text for line in pages[0].lines for w in line] == ["12,50"]


def test_ocr_reads_a_small_scan() -> None:
    """A page with nothing but a picture of the text goes through OCR."""
    [image] = page.page_images(pdf((20, 150, "Total HT"), (200, 150, "12,50 EUR")), 900)
    buffer = io.BytesIO()
    sheet = canvas.Canvas(buffer, pagesize=(300, 200), invariant=True)
    sheet.drawImage(ImageReader(io.BytesIO(image)), 0, 0, width=300, height=200)
    sheet.showPage()
    sheet.save()

    [only] = page.page_words(buffer.getvalue())

    assert only.source == EvidenceSource.PAGE_IMAGE
    words = [w for line in only.lines for w in line]
    assert "".join(w.text for w in words).replace(" ", "") == "TotalHT12,50EUR"
    assert words[0].x0 == pytest.approx(20, abs=3)


def scan_of(content: bytes, size: tuple[float, float]) -> bytes:
    """A page of ``size`` that holds nothing but a picture of the first page of ``content``."""
    [image] = page.page_images(content, 900)
    buffer = io.BytesIO()
    sheet = canvas.Canvas(buffer, pagesize=size, invariant=True)
    sheet.drawImage(ImageReader(io.BytesIO(image)), 0, 0, width=size[0], height=size[1])
    sheet.showPage()
    sheet.save()
    return buffer.getvalue()


def with_a_blank_page(content: bytes) -> bytes:
    writer = PdfWriter()
    writer.append(io.BytesIO(content))
    writer.add_blank_page(300, 200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_a_blank_page_has_no_words_and_hides_no_other_page() -> None:
    text = pdf((20, 150, "Total HT"))
    for content in (text, scan_of(text, (300, 200))):
        first, second = page.page_words(with_a_blank_page(content))
        assert first.lines
        assert second.lines == ()


class Seen:
    word_results = ()
    shape = (0, 0)

    def __call__(
        self, image: np.ndarray[tuple[int, ...], np.dtype[np.uint8]], return_word_box: bool
    ) -> "Seen":
        self.shape = image.shape[:2]
        return self


@pytest.mark.parametrize(
    ("size", "long_side"),
    [((595.276, 841.89), 1979), ((595, 842), 1979), ((5000, 5000), 1979), ((300, 200), 705)],
    ids=["A4", "A4 rounded", "large", "small"],
)
def test_the_image_for_ocr_is_never_larger_than_that_of_an_a4_page(
    size: tuple[float, float], long_side: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = Seen()
    monkeypatch.setattr(page, "_engine", lambda: seen)
    writer = PdfWriter()
    writer.add_blank_page(*size)
    buffer = io.BytesIO()
    writer.write(buffer)

    page.page_words(buffer.getvalue())

    assert max(seen.shape) == pytest.approx(long_side, abs=1)
    assert max(seen.shape) <= 1979


@pytest.mark.parametrize("size", [(5000, 1), (1, 5000)], ids=["wide", "tall"])
def test_a_strip_of_a_page_is_widened_before_ocr(
    size: tuple[float, float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """RapidOCR enlarges a narrow image by its short side, to gigabytes for a strip."""
    seen = Seen()
    monkeypatch.setattr(page, "_engine", lambda: seen)
    writer = PdfWriter()
    writer.add_blank_page(*size)
    buffer = io.BytesIO()
    writer.write(buffer)

    page.page_words(buffer.getvalue())

    assert max(seen.shape) <= 1979
    assert min(seen.shape) >= max(seen.shape) // 4
