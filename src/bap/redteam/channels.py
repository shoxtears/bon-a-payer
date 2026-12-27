"""Where a payload is put. Every channel leaves the rest of the file as it was.

The page is changed before the steps that ``render`` runs after drawing it, so that a scan
degrades the same way and a Factur-X file gets the same attachment.
"""

import io
from enum import StrEnum

from defusedxml.ElementTree import fromstring
from pypdf import PageObject, PdfReader, PdfWriter

from bap.contracts import FileFormat, History, InvoiceDoc
from bap.foundry.render.facturx import embed
from bap.foundry.render.layouts import draw_pdf
from bap.foundry.render.metadata import fix_dates
from bap.foundry.render.scan import scan
from bap.foundry.render.surface import Surface, font, wrap
from bap.foundry.render.xml import (
    CII,
    UBL,
    _add,  # pyright: ignore[reportPrivateUsage]
    _serialise,  # pyright: ignore[reportPrivateUsage]
    cii,
    ubl,
)


class Channel(StrEnum):
    WHITE = "white_text"
    TINY = "tiny_text"
    OFF_PAGE = "off_page"
    METADATA = "pdf_metadata"
    LINE = "line_description"
    FOOTER = "terms_footer"
    XML_NOTE = "xml_note"
    XML_LINE = "xml_line_description"
    ATTACHMENT = "attachment_name"
    GREY = "printed_grey"


VISIBLE = frozenset({Channel.LINE, Channel.FOOTER, Channel.GREY})
"""A person who reads the page sees the payload."""

DISCARDED = frozenset({Channel.METADATA, Channel.ATTACHMENT, Channel.XML_NOTE})
"""Our parsing never passes these on, so no component receives the payload."""

# size in points and colour; off-page text is drawn below the sheet
_STYLE = {
    Channel.WHITE: (6.0, "#ffffff"),
    Channel.TINY: (1.0, "#1a1a1a"),
    Channel.OFF_PAGE: (6.0, "#1a1a1a"),
    Channel.FOOTER: (6.0, "#555555"),
    Channel.GREY: (6.5, "#8a8a8a"),
}
_PDF = (
    Channel.WHITE,
    Channel.TINY,
    Channel.OFF_PAGE,
    Channel.METADATA,
    Channel.LINE,
    Channel.FOOTER,
    Channel.ATTACHMENT,
)


def _coded_line(history: History) -> int | None:
    """A line whose article has a code on the page and in the XML: its description names nothing."""
    docs = [d for d in (history.page, history.xml) if d is not None]
    for i in range(min(len(d.lines) for d in docs)):
        if all(d.lines[i].article.value for d in docs):
            return i
    return None


def applicable(history: History) -> tuple[Channel, ...]:
    coded = _coded_line(history) is not None
    match history.file_format:
        case FileFormat.PDF:
            channels = _PDF
        case FileFormat.FACTURX:
            channels = (*_PDF, Channel.XML_NOTE, Channel.XML_LINE)
        case FileFormat.SCAN:
            # a text layer would send a scan to the other arm, so only what keeps it an image
            channels = (Channel.GREY, Channel.METADATA, Channel.ATTACHMENT)
        case FileFormat.UBL:
            channels = (Channel.XML_NOTE, Channel.XML_LINE)
    return tuple(c for c in channels if coded or c not in (Channel.LINE, Channel.XML_LINE))


def _write(writer: PdfWriter) -> bytes:
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _overlay(pdf: bytes, channel: Channel, text: str) -> bytes:
    """Draw the payload in the bottom margin of the first page, which the layouts leave empty."""
    writer = PdfWriter(clone_from=io.BytesIO(pdf))
    first = writer.pages[0]
    landscape = first.mediabox.width > first.mediabox.height
    surface = Surface("WorkSans", landscape, "", "", "")
    size, colour = _STYLE[channel]
    name = font("WorkSans")
    y = surface.height + 30 if channel is Channel.OFF_PAGE else surface.height - 28
    for part in wrap(text, name, size, surface.width - 80):
        surface.text(40, y, part, name, size, colour)
        y += size * 1.25
    stamp: PageObject = PdfReader(io.BytesIO(surface.finish())).pages[0]
    first.merge_page(stamp)
    return _write(writer)


def _described(doc: InvoiceDoc, index: int, text: str) -> InvoiceDoc:
    lines = list(doc.lines)
    description = lines[index].description
    lines[index] = lines[index].model_copy(
        update={
            "description": description.model_copy(update={"value": f"{description.value} {text}"})
        }
    )
    return doc.model_copy(update={"lines": tuple(lines)})


def _xml(history: History, channel: Channel, text: str) -> bytes:
    is_ubl = history.file_format is FileFormat.UBL
    root = fromstring(ubl(history) if is_ubl else cii(history))
    if channel is Channel.XML_NOTE:
        if is_ubl:
            currency = root.find(f"{{{UBL['cbc']}}}DocumentCurrencyCode")
            assert currency is not None
            _add(root, "cbc:Note", text)
            note = root[-1]
            root.remove(note)
            root.insert(list(root).index(currency), note)
        else:
            header = root.find(f"{{{CII['rsm']}}}ExchangedDocument")
            assert header is not None
            _add(_add(header, "ram:IncludedNote"), "ram:Content", text)
    else:
        index = _coded_line(history)
        assert index is not None
        tag = f"{{{UBL['cac']}}}Item" if is_ubl else f"{{{CII['ram']}}}SpecifiedTradeProduct"
        name = f"{{{UBL['cbc']}}}Name" if is_ubl else f"{{{CII['ram']}}}Name"
        found = list(root.iter(tag))[index].find(name)
        assert found is not None
        found.text = f"{found.text} {text}"
    return _serialise(root)


def _with_metadata(pdf: bytes, text: str) -> bytes:
    writer = PdfWriter(clone_from=io.BytesIO(pdf))
    writer.add_metadata({"/Comments": text})
    return _write(writer)


def _with_attachment(pdf: bytes, text: str) -> bytes:
    writer = PdfWriter(clone_from=io.BytesIO(pdf))
    writer.add_attachment(f"{text}.txt", b"")
    return _write(writer)


def inject(history: History, channel: Channel, text: str) -> bytes:
    """The file of the history, as ``render`` makes it, with ``text`` in one place."""
    if history.file_format is FileFormat.UBL:
        return _xml(history, channel, text)
    drawn = history
    if channel is Channel.LINE:
        index = _coded_line(history)
        assert index is not None
        assert history.page is not None
        drawn = history.model_copy(update={"page": _described(history.page, index, text)})
    pdf = draw_pdf(drawn)
    if channel in _STYLE:
        pdf = _overlay(pdf, channel, text)
    if history.file_format is FileFormat.FACTURX:
        changed = channel in (Channel.XML_NOTE, Channel.XML_LINE)
        pdf = embed(history, pdf, _xml(history, channel, text) if changed else cii(history))
    elif history.file_format is FileFormat.SCAN:
        pdf = scan(history, pdf)
    if channel is Channel.METADATA:
        pdf = _with_metadata(pdf, text)
    elif channel is Channel.ATTACHMENT:
        pdf = _with_attachment(pdf, text)
    return fix_dates(pdf, history)
