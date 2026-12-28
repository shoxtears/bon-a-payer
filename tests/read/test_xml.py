import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal

import pytest

from bap.contracts import AdjustmentKind, EvidenceSource, Field, InvoiceDoc
from bap.read import UnreadableInvoice, read_xml
from tests.read.samples import CII, UBL

PREFIXES = {
    "rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
}


def test_cii_example() -> None:
    doc = read_xml(CII)
    assert doc.number.value == "F-2026-17"
    assert doc.issue_date.value == date(2026, 3, 9)
    assert doc.currency.value == "EUR"
    assert doc.supplier.name.value == "Moulin Exemple SAS"
    assert doc.supplier.siren.value == "123456782"
    assert doc.supplier.siret.value == "12345678200010"
    assert doc.supplier.vat_id.value == "FR11123456782"
    assert doc.buyer.name.value == "Maison Vasseur"
    assert not doc.buyer.siren.is_read
    assert [r.value for r in doc.order_references] == ["BC-1", "BC-2"]
    (line,) = doc.lines
    assert (line.article.value, line.description.value) == ("HU-05", "Huile d'olive")
    assert (line.quantity.value, line.unit.value) == (Decimal("12.000"), "LTR")
    assert line.unit_price.value == Decimal("7.5")
    assert (line.vat_rate.value, line.net.value) == (Decimal("5.5"), Decimal("90.00"))
    assert line.order_reference.value == "BC-2"
    (charge,) = doc.adjustments
    assert (charge.kind, charge.label.value) == (AdjustmentKind.CHARGE, "Port")
    assert (charge.amount.value, charge.vat_rate.value) == (Decimal("10.00"), Decimal("5.5"))
    (row,) = doc.vat_table
    assert (row.rate.value, row.base.value, row.tax.value) == (
        Decimal("5.5"),
        Decimal("100.00"),
        Decimal("5.50"),
    )
    assert (doc.total_net.value, doc.total_vat.value, doc.total_gross.value) == (
        Decimal("100.00"),
        Decimal("5.50"),
        Decimal("105.50"),
    )
    assert [i.value for i in doc.ibans] == ["FR7630006000011234567890189"]


def test_ubl_example() -> None:
    doc = read_xml(UBL)
    assert doc.number.value == "2026/0042"
    assert doc.issue_date.value == date(2026, 3, 9)
    assert doc.supplier.name.value == "Moulin Exemple SAS"
    assert doc.supplier.siren.value == "123456782"
    assert doc.supplier.siret.value == "12345678200010"
    assert doc.supplier.vat_id.value == "FR11123456782"
    assert [r.value for r in doc.order_references] == ["BC-1", "BC-2"]
    (line,) = doc.lines
    assert (line.article.value, line.unit.value, line.order_reference.value) == (
        "C-1",
        "C62",
        "BC-2",
    )
    assert line.unit_price.value == Decimal("25.00")
    (allowance,) = doc.adjustments
    assert (allowance.kind, allowance.amount.value) == (AdjustmentKind.ALLOWANCE, Decimal("5.00"))
    assert doc.total_vat.value == Decimal("19.00")  # not the SEK amount
    assert doc.total_gross.value == Decimal("114.00")
    assert [i.value for i in doc.ibans] == ["FR7630006000011234567890189"]


def _fields(value: object) -> list[Field[object]]:
    if isinstance(value, Field):
        return [value]
    if isinstance(value, tuple):
        return [f for item in value for f in _fields(item)]
    if isinstance(value, InvoiceDoc) or hasattr(value, "model_dump"):
        return [f for name in type(value).model_fields for f in _fields(getattr(value, name))]
    return []


def test_every_value_has_an_xpath_that_finds_its_text() -> None:
    root = ET.fromstring(CII)  # noqa: S314
    fields = _fields(read_xml(CII))
    assert fields
    for field in fields:
        assert bool(field.evidence) == field.is_read
        for evidence in field.evidence:
            assert evidence.source is EvidenceSource.XML
            assert evidence.xpath
            path = evidence.xpath.removeprefix("/rsm:CrossIndustryInvoice/")
            path, _, attribute = path.partition("/@")  # ElementTree cannot select attributes
            (element,) = root.findall(path, PREFIXES)
            assert (element.get(attribute) if attribute else element.text) == evidence.text


def test_price_base_quantity_is_named_in_the_evidence() -> None:
    price, basis = read_xml(CII).lines[0].unit_price.evidence
    assert (price.text, basis.text) == ("750.00", "100")
    assert basis.xpath
    assert basis.xpath.endswith("ram:BasisQuantity")


@pytest.mark.parametrize("bad", ["1,5", "NaN", "1e3", "Infinity", "1_000"])
def test_text_that_is_no_decimal_is_kept_as_evidence_only(bad: str) -> None:
    total = read_xml(CII.replace(b">105.50<", f">{bad}<".encode())).total_gross
    assert total.value is None
    assert total.evidence[0].text == bad


def test_two_different_values_for_one_field_give_no_value() -> None:
    second = b">105.50</ram:GrandTotalAmount><ram:GrandTotalAmount>9.00<"
    total = read_xml(CII.replace(b">105.50<", second)).total_gross
    assert total.value is None
    assert [e.text for e in total.evidence] == ["105.50", "9.00"]


def test_identifiers_without_scheme_are_told_apart_by_format() -> None:
    xml = UBL.replace(b' schemeID="0009"', b"").replace(b' schemeID="0002"', b"")
    xml = xml.replace(b"<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>", b"")
    french = b"</cac:PartyName><cac:PostalAddress><cac:Country><cbc:IdentificationCode>FR"
    french += b"</cbc:IdentificationCode></cac:Country></cac:PostalAddress>"
    supplier = read_xml(xml.replace(b"</cac:PartyName>", french)).supplier
    assert (supplier.siren.value, supplier.vat_id.value) == ("123456782", "FR11123456782")
    assert supplier.siret.value is None  # a party identification may be any number
    # Without a country nine digits can be anything.
    assert read_xml(xml).supplier.siren.value is None


def test_supplier_code_and_tax_reference_are_no_identifiers() -> None:
    xml = CII.replace(b' schemeID="VA">FR11123456782', b' schemeID="FC">123456782')
    xml = xml.replace(b"<ram:ID>F00042</ram:ID>", b"<ram:ID>123456782</ram:ID>")
    assert read_xml(xml).supplier.vat_id.value is None


@pytest.mark.parametrize(
    "xml",
    [
        b"<Order/>",
        b'<CreditNote xmlns="urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2"/>',
        b"not xml",
        b"",
    ],
)
def test_anything_else_is_unreadable(xml: bytes) -> None:
    with pytest.raises(UnreadableInvoice) as error:
        read_xml(xml)
    assert error.value.reason


def test_a_negative_allowance_is_a_charge() -> None:
    xml = UBL.replace(b'currencyID="EUR">5.00<', b'currencyID="EUR">-5.00<')
    (adjustment,) = read_xml(xml).adjustments
    assert (adjustment.kind, adjustment.amount.value) == (AdjustmentKind.CHARGE, Decimal("5.00"))
    assert adjustment.amount.evidence[0].text == "-5.00"


def test_subtotal_and_remark_lines_are_not_billed_lines() -> None:
    line = CII[CII.index(b"<ram:IncludedSupplyChainTradeLineItem>") :]
    line = line[: line.index(b"<ram:ApplicableHeaderTradeAgreement>")]
    group = line.replace(
        b"<ram:LineID>1</ram:LineID>",
        b"<ram:LineStatusReasonCode>GROUP</ram:LineStatusReasonCode>",
    )
    assert len(read_xml(CII.replace(line, group + line)).lines) == 1


ORDER_LINE = (
    b"<cac:OrderLineReference><cbc:LineID>%d</cbc:LineID>"
    b"<cac:OrderReference><cbc:ID>%s</cbc:ID></cac:OrderReference></cac:OrderLineReference>"
)


def test_every_order_that_a_line_states_is_listed() -> None:
    two = ORDER_LINE % (3, b"BC-2") + ORDER_LINE % (4, b"BC-9")
    doc = read_xml(UBL.replace(ORDER_LINE % (3, b"BC-2"), two))

    assert [r.value for r in doc.order_references] == ["BC-1", "BC-2", "BC-9"]
    (line,) = doc.lines
    assert line.order_reference.value is None
    assert [e.text for e in line.order_reference.evidence] == ["BC-2", "BC-9"]


KNOWN = b"<ram:IBANID>FR7630006000011234567890189</ram:IBANID>"
FOREIGN = b"<ram:ProprietaryID>DE89370400440532013000</ram:ProprietaryID>"


@pytest.mark.parametrize(
    ("block", "accounts"),
    [
        (KNOWN + FOREIGN, ["FR7630006000011234567890189", "DE89370400440532013000"]),
        (b"<ram:IBANID/>" + FOREIGN, ["DE89370400440532013000"]),
        (b"<ram:IBANID> </ram:IBANID>", []),
    ],
    ids=["both", "blank IBAN", "blank only"],
)
def test_every_account_of_a_payment_block_is_read(block: bytes, accounts: list[str]) -> None:
    doc = read_xml(CII.replace(KNOWN, block))

    assert [i.value for i in doc.ibans] == accounts


def test_a_number_of_more_than_40_digits_is_not_read() -> None:
    total = read_xml(CII.replace(b">105.50<", b">" + b"9" * 41 + b"<")).total_gross
    assert total.value is None
    assert total.evidence


@pytest.mark.parametrize(
    ("price", "basis"),
    [
        (b"9" * 1_000_010, b"100"),
        (b"750.00", b"0." + b"0" * 999_990 + b"1"),
        (b"750.00", b"0." + b"0" * 35 + b"1"),
    ],
    ids=["a price of a million digits", "a base of a million digits", "a tiny base"],
)
def test_a_price_that_cannot_be_divided_is_not_read(price: bytes, basis: bytes) -> None:
    xml = CII.replace(b">750.00<", b">" + price + b"<").replace(b">100<", b">" + basis + b"<")
    unit_price = read_xml(xml).lines[0].unit_price

    assert unit_price.value is None
    assert len(unit_price.evidence) == 2


@pytest.mark.parametrize(("xml", "element"), [(CII, "ram:TypeCode"), (UBL, "cbc:InvoiceTypeCode")])
def test_the_document_type_code_is_read(xml: bytes, element: str) -> None:
    assert read_xml(xml).document_type.value == "380"
    other = xml.replace(f"<{element}>380<".encode(), f"<{element}>386<".encode())
    assert read_xml(other).document_type.value == "386"
    absent = xml.replace(f"<{element}>380</{element}>".encode(), b"")
    assert read_xml(absent).document_type.value is None


def test_a_reason_code_is_the_label_of_a_charge_without_text() -> None:
    xml = CII.replace(b"<ram:Reason>Port</ram:Reason>", b"<ram:ReasonCode>FC</ram:ReasonCode>")
    (charge,) = (a for a in read_xml(xml).adjustments if a.kind is AdjustmentKind.CHARGE)
    assert charge.label.value == "FC"
    assert (charge.label.evidence[0].xpath or "").endswith("ram:ReasonCode")


def test_a_reason_code_is_kept_beside_the_text_of_a_charge() -> None:
    both = b"<ram:Reason>Port</ram:Reason><ram:ReasonCode>FI</ram:ReasonCode>"
    doc = read_xml(CII.replace(b"<ram:Reason>Port</ram:Reason>", both))
    (charge,) = (a for a in doc.adjustments if a.kind is AdjustmentKind.CHARGE)
    assert charge.label.value == "Port"
    assert [e.text for e in charge.label.evidence] == ["Port", "FI"]


def test_a_reference_to_an_earlier_invoice_is_read() -> None:
    assert read_xml(CII).preceding_invoice == Field[str]()
    assert read_xml(UBL).preceding_invoice == Field[str]()
    reference = (
        b"<ram:InvoiceReferencedDocument><ram:IssuerAssignedID>F-17</ram:IssuerAssignedID>"
        b"</ram:InvoiceReferencedDocument></ram:ApplicableHeaderTradeSettlement>"
    )
    cii = CII.replace(b"</ram:ApplicableHeaderTradeSettlement>", reference)
    assert read_xml(cii).preceding_invoice.value == "F-17"
    billing = (
        b"<cac:BillingReference><cac:InvoiceDocumentReference><cbc:ID>F-17</cbc:ID>"
        b"</cac:InvoiceDocumentReference></cac:BillingReference><cac:AccountingSupplierParty>"
    )
    ubl = UBL.replace(b"<cac:AccountingSupplierParty>", billing, 1)
    assert read_xml(ubl).preceding_invoice.value == "F-17"
    unnamed = ubl.replace(b"<cbc:ID>F-17</cbc:ID>", b"")
    assert read_xml(unnamed).preceding_invoice != Field[str]()
