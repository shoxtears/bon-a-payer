# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownLambdaType=false
# reportlab, pypdf and RapidOCR come without types.
import io
import unicodedata

import pytest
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
