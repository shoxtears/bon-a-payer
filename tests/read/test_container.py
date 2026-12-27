import io

import pytest
from pypdf import PdfWriter
from pypdf.generic import NameObject
from reportlab.pdfgen.canvas import Canvas

from bap.read import UnreadableInvoice, open_file
from tests.read.samples import CII, UBL
from tests.read.test_security import pdf


def test_xml_file() -> None:
    for xml in (UBL, b"\xef\xbb\xbf" + CII[CII.index(b"<rsm:") :]):
        opened = open_file(xml)
        assert opened.media_type == "application/xml"
        assert opened.xml == xml
        assert (opened.page_count, opened.has_text_layer) == (0, False)


def test_pdf_with_and_without_text() -> None:
    out = io.BytesIO()
    canvas = Canvas(out)
    canvas.drawString(10, 10, "Facture")
    canvas.showPage()
    canvas.showPage()
    canvas.save()
    opened = open_file(out.getvalue())
    assert opened.media_type == "application/pdf"
    assert (opened.xml, opened.page_count, opened.has_text_layer) == (None, 2, True)
    assert open_file(pdf()).has_text_layer is False


@pytest.mark.parametrize(
    "name", ["factur-x.xml", "zugferd-invoice.xml", "ZUGFeRD-invoice.xml", "xrechnung.xml"]
)
def test_known_names(name: str) -> None:
    assert open_file(pdf((name, CII))).xml == CII


def test_other_attachments_are_not_the_invoice() -> None:
    assert open_file(pdf(("delivery.xml", CII), ("photo.png", b"x"))).xml is None
    both = pdf(("factur-x.xml", CII), ("additional_data.xml", b"<a/>"))
    assert open_file(both).xml == CII


@pytest.mark.parametrize(("relationship", "found"), [("/Alternative", True), ("/Data", False)])
def test_unknown_name_is_found_by_relationship(relationship: str, found: bool) -> None:
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    attached = writer.add_attachment("factur-y.xml", CII)
    attached.associated_file_relationship = NameObject(relationship)
    out = io.BytesIO()
    writer.write(out)
    assert open_file(out.getvalue()).xml == (CII if found else None)


@pytest.mark.parametrize("content", [b"", b"\x89PNG\r\n\x1a\n", b"hello"])
def test_unsupported_content(content: bytes) -> None:
    with pytest.raises(UnreadableInvoice, match="neither"):
        open_file(content)
