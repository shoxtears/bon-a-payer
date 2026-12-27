"""The pages of a stored PDF: their size in points, and their image."""

# pypdfium2 has no types.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportArgumentType=false

import io
import threading
from pathlib import Path

import pypdfium2 as pdfium

from bap.read.container import open_file
from bap.read.xml import UnreadableInvoice
from services.api.models import PageSize

DPI = 150
LONG_SIDE = 3000
"""Pixels. A larger page is drawn below 150 dpi."""
# pdfium must not be entered by two threads at once.
_PDFIUM = threading.Lock()


def sizes(content: bytes) -> tuple[PageSize, ...]:
    """Empty for an XML file and for a file that cannot be read."""
    with _PDFIUM:
        try:
            if open_file(content).media_type != "application/pdf":
                return ()
        except UnreadableInvoice:
            return ()
        document = pdfium.PdfDocument(content)
        try:
            found = [document.get_page_size(i) for i in range(len(document))]
        finally:
            document.close()
    return tuple(PageSize(width=width, height=height) for width, height in found)


def image(content: bytes, number: int, cached: Path) -> bytes | None:
    """The page as PNG, counted from 1. None when there is no such page."""
    if cached.exists():
        return cached.read_bytes()
    pages = sizes(content)
    if not 1 <= number <= len(pages):
        return None
    size = pages[number - 1]
    scale = min(DPI / 72, LONG_SIDE / max(size.width, size.height))
    out = io.BytesIO()
    with _PDFIUM:
        document = pdfium.PdfDocument(content)
        try:
            document[number - 1].render(scale=scale).to_pil().save(out, "PNG")
        finally:
            document.close()
    png = out.getvalue()
    cached.parent.mkdir(parents=True, exist_ok=True)
    partial = cached.with_suffix(f".{threading.get_ident()}.part")
    partial.write_bytes(png)
    partial.replace(cached)
    return png
