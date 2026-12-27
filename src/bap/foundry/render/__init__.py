"""Turns a history into the file its supplier would send."""

from dataclasses import dataclass

from bap.contracts import FileFormat, History
from bap.foundry.render.facturx import embed
from bap.foundry.render.layouts import draw_pdf
from bap.foundry.render.metadata import fix_dates
from bap.foundry.render.scan import scan
from bap.foundry.render.xml import cii, ubl

__all__ = ["RenderedFile", "render"]


@dataclass(frozen=True)
class RenderedFile:
    content: bytes
    media_type: str
    filename: str


def render(history: History) -> RenderedFile:
    """The same history gives the same bytes."""
    if history.file_format is FileFormat.UBL:
        return RenderedFile(ubl(history), "application/xml", f"{history.history_id}.xml")
    content = draw_pdf(history)
    if history.file_format is FileFormat.FACTURX:
        content = embed(history, content, cii(history))
    elif history.file_format is FileFormat.SCAN:
        content = scan(history, content)
    content = fix_dates(content, history)
    return RenderedFile(content, "application/pdf", f"{history.history_id}.pdf")
