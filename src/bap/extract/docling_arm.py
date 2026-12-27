# pyright: reportMissingImports=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# Docling is in its own dependency group, which only the machine that runs the arm installs.
"""Docling turns the file into markdown; a model then reads that text.

Nothing else imports Docling. Its layout and table models are downloaded at the first run.
"""

import io
from collections.abc import Callable

from docling.datamodel.base_models import DocumentStream, InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
from docling.document_converter import DocumentConverter, PdfFormatOption


def converter() -> Callable[[bytes], str]:
    """A converter to markdown, with the same OCR engine as the other arms for scans."""
    options = PdfPipelineOptions(ocr_options=RapidOcrOptions(backend="onnxruntime"))
    docling = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )
    done: dict[bytes, str] = {}

    def markdown(content: bytes) -> str:
        if content not in done:
            stream = DocumentStream(name="invoice.pdf", stream=io.BytesIO(content))
            done[content] = str(docling.convert(stream).document.export_to_markdown())
        return done[content]

    return markdown
