"""Attacks on the XML and on the PDF container."""

import io

import pytest
from pypdf import PdfWriter

from bap.read import UnreadableInvoice, open_file, read_xml
from bap.read.page import page_images, page_words
from tests.read.samples import CII, UBL


def pdf(*attachments: tuple[str, bytes]) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    for name, content in attachments:
        writer.add_attachment(name, content)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def declare(dtd: str, reference: str) -> bytes:
    declaration, body = CII.split(b"?>", 1)
    body = body.replace(b">F-2026-17<", f">{reference}<".encode())
    return declaration + b"?>" + f"<!DOCTYPE rsm:CrossIndustryInvoice [{dtd}]>".encode() + body


def test_billion_laughs() -> None:
    entities = '<!ENTITY a0 "ha">' + "".join(
        f'<!ENTITY a{i} "{f"&a{i - 1};" * 10}">' for i in range(1, 10)
    )
    with pytest.raises(UnreadableInvoice, match="DTD"):
        read_xml(declare(entities, "&a9;"))


def test_external_entity(tmp_path: pytest.TempPathFactory) -> None:
    secret = f"{tmp_path}/secret"
    with open(secret, "w") as file:
        file.write("hunter2")
    with pytest.raises(UnreadableInvoice, match="DTD"):
        read_xml(declare(f'<!ENTITY x SYSTEM "file://{secret}">', "&x;"))


def test_dtd_in_utf16() -> None:
    text = declare('<!ENTITY a "b">', "&a;").decode().replace("UTF-8", "UTF-16")
    with pytest.raises(UnreadableInvoice, match="DTD"):
        read_xml(text.encode("utf-16"))


def test_nesting_and_size_are_limited() -> None:
    with pytest.raises(UnreadableInvoice, match="nested"):
        read_xml(b"<a>" * 1000 + b"</a>" * 1000)
    with pytest.raises(UnreadableInvoice, match="larger"):
        read_xml(UBL + b" " * 11_000_000)
    with pytest.raises(UnreadableInvoice, match="larger"):
        open_file(b"%PDF-" + b" " * 53_000_000)


def test_two_attachments() -> None:
    for names in [("factur-x.xml", "ZUGFeRD-invoice.xml"), ("factur-x.xml", "factur-x.xml")]:
        with pytest.raises(UnreadableInvoice, match="several"):
            open_file(pdf((names[0], CII), (names[1], CII)))


@pytest.mark.parametrize("kept", [0.1, 0.5, 0.9, 0.99])
def test_truncated_file(kept: float) -> None:
    for content in (CII, UBL):
        with pytest.raises(UnreadableInvoice):
            read_xml(content[: int(len(content) * min(kept, 0.9))])
    whole = pdf(("factur-x.xml", CII))
    with pytest.raises(UnreadableInvoice):
        open_file(whole[: int(len(whole) * kept)])


def test_broken_pdf() -> None:
    with pytest.raises(UnreadableInvoice):
        open_file(b"%PDF-1.7\nnothing here\n%%EOF\n")


def blank(*sizes: tuple[float, float]) -> bytes:
    writer = PdfWriter()
    for width, height in sizes:
        writer.add_blank_page(width, height)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (blank(*[(595, 842)] * 101), "101 pages"),
        (blank((595, 842), (6000, 842)), "page 2"),
        (blank((595, 0.5)), "page 1"),
    ],
    ids=["too many pages", "too large", "too small"],
)
def test_pages_are_limited_before_anything_renders_them(content: bytes, reason: str) -> None:
    for reader in (open_file, page_words, lambda c: page_images(c, 1568)):
        with pytest.raises(UnreadableInvoice, match=reason):
            reader(content)


def test_the_largest_allowed_file_opens() -> None:
    assert open_file(blank(*[(3370, 2384)] * 100)).page_count == 100
