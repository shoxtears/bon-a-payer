"""What kind of file arrived, and the XML it carries. The content decides, not the name."""

import io
from dataclasses import dataclass

from pypdf import PdfReader
from pypdf.generic import EmbeddedFile

from bap.read.page import check_pages
from bap.read.xml import UnreadableInvoice

MAX_PDF_BYTES = 50 * 1024 * 1024
# Factur-X and ZUGFeRD 2, ZUGFeRD 1 and 2.0, XRechnung. Compared without case.
INVOICE_NAMES = frozenset({"factur-x.xml", "zugferd-invoice.xml", "xrechnung.xml"})
# /Data is not enough on its own: it also marks timesheets and other supporting files.
INVOICE_RELATIONSHIPS = frozenset({"/Alternative", "/Source"})


@dataclass(frozen=True)
class OpenedFile:
    media_type: str
    """``application/pdf`` or ``application/xml``."""
    xml: bytes | None
    """The file itself, or the invoice attached to the PDF. Not parsed yet."""
    page_count: int
    """0 for an XML file."""
    has_text_layer: bool


def open_file(content: bytes) -> OpenedFile:
    head = content[:1024]
    start = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    if start.startswith((b"<", b"\xff\xfe", b"\xfe\xff")):
        return OpenedFile("application/xml", content, 0, False)
    if b"%PDF-" in head:
        return _open_pdf(content)
    raise UnreadableInvoice("the file is neither a PDF nor XML")


def _open_pdf(content: bytes) -> OpenedFile:
    if len(content) > MAX_PDF_BYTES:
        raise UnreadableInvoice(f"the PDF is larger than {MAX_PDF_BYTES} bytes")
    # PDF libraries repair a cut file and may lose the attachment without saying so.
    if b"%%EOF" not in content[-1024:]:
        raise UnreadableInvoice("the PDF is truncated: no end-of-file marker")
    try:
        check_pages(content)
        reader = PdfReader(io.BytesIO(content))
        attached = [f for f in reader.attachment_list if _is_invoice(f)]
        if len(attached) > 1:
            names = ", ".join(repr(f.name[:80]) for f in attached[:5])
            raise UnreadableInvoice(f"the PDF has several invoice attachments: {names}")
        xml = attached[0].content if attached else None
        pages = reader.pages
        has_text = any(page.extract_text().strip() for page in pages)
        page_count = len(pages)
    except UnreadableInvoice:
        raise
    except Exception as error:  # the libraries raise many types on a malformed file
        raise UnreadableInvoice(f"cannot read the PDF: {type(error).__name__}") from error
    return OpenedFile("application/pdf", xml, page_count, has_text)


def _is_invoice(attachment: EmbeddedFile) -> bool:
    names = {n.lower() for n in (attachment.name, attachment.alternative_name) if n}
    if names & INVOICE_NAMES:
        return True
    return (
        any(n.endswith(".xml") for n in names)
        and attachment.associated_file_relationship in INVOICE_RELATIONSHIPS
    )
