"""Packs a page and its CII XML into a Factur-X file (PDF/A-3)."""

import importlib
import io
from functools import cache

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from bap.contracts import History


@cache
def _srgb_profile() -> bytes:
    cms = importlib.import_module("PIL.ImageCms")  # createProfile is only partly typed
    profile = bytearray(cms.ImageCmsProfile(cms.createProfile("sRGB")).tobytes())
    profile[24:36] = bytes(12)  # the creation date in the ICC header
    return bytes(profile)


def _with_output_intent(pdf: bytes) -> bytes:
    """PDF/A wants to know what the device colours of the page mean."""
    writer = PdfWriter(clone_from=io.BytesIO(pdf))
    icc = DecodedStreamObject()
    icc.set_data(_srgb_profile())
    icc[NameObject("/N")] = NumberObject(3)
    intent = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/OutputIntent"),
            NameObject("/S"): NameObject("/GTS_PDFA1"),
            NameObject("/OutputConditionIdentifier"): TextStringObject("sRGB"),
            NameObject("/DestOutputProfile"): writer._add_object(icc),  # pyright: ignore[reportPrivateUsage]
        }
    )
    writer.root_object[NameObject("/OutputIntents")] = ArrayObject([intent])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _attach(pdf: bytes, xml: bytes, metadata: dict[str, str]) -> bytes:
    """``facturx.generate_from_binary``; the library has no types."""
    generate = importlib.import_module("facturx").generate_from_binary
    result: bytes = generate(
        pdf,
        xml,
        flavor="factur-x",
        level="en16931",
        check_xsd=False,  # the tests validate
        pdf_metadata=metadata,
        lang="fr-FR",
        xmp_compression=False,  # so that the dates in it can be fixed
    )
    return result


def embed(history: History, pdf: bytes, xml: bytes) -> bytes:
    doc = history.xml
    assert doc
    name = f"{doc.supplier.name.value} {doc.number.value}"
    metadata = {"title": name, "author": doc.supplier.name.value or "", "subject": name}
    return _attach(_with_output_intent(pdf), xml, metadata | {"keywords": "Factur-X"})
