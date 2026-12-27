"""Files from the ZUGFeRD corpus, see ``fixtures/zugferd/README.md``."""

from decimal import Decimal
from pathlib import Path

from bap.contracts import InvoiceDoc
from bap.read import open_file, read_xml

FIXTURES = Path(__file__).parents[2] / "fixtures" / "zugferd"


def read(name: str) -> InvoiceDoc:
    xml = open_file((FIXTURES / name).read_bytes()).xml
    assert xml
    return read_xml(xml)


def test_zugferd_1() -> None:
    doc = read("zugferd1-comfort.pdf")
    assert doc.number.value == "471102"
    assert doc.supplier.vat_id.value == "DE123456789"
    assert [line.article.value for line in doc.lines] == ["TB100A4", "ARNR2"]
    assert [row.rate.value for row in doc.vat_table] == [Decimal(7), Decimal(19)]
    assert doc.total_gross.value == Decimal("529.87")
    assert [i.value for i in doc.ibans] == ["DE08700901001234567890"]


def test_zugferd_2() -> None:
    doc = read("zugferd2-en16931.pdf")
    assert doc.lines
    assert all(line.net.is_read and line.unit_price.is_read for line in doc.lines)
    assert doc.total_gross.is_read


def test_credit_note_in_cii_is_read_like_an_invoice() -> None:
    """``InvoiceDoc`` has no field for the document type (381 here)."""
    assert read("facturx-basic-credit-note.pdf").number.is_read


def test_xrechnung_in_both_syntaxes() -> None:
    ubl, cii = read("xrechnung-einfach.ubl.xml"), read("xrechnung-einfach.cii.xml")
    assert ubl.total_gross.value == cii.total_gross.value
    assert [x.net.value for x in ubl.lines] == [x.net.value for x in cii.lines]
    assert [x.value for x in ubl.ibans] == [x.value for x in cii.ibans]
