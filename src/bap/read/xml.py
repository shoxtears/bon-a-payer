"""Reads CII (ZUGFeRD 1.0, Factur-X and ZUGFeRD 2.x, XRechnung) and UBL 2.1 invoices.

The XML is untrusted. Values are taken as they are stated: nothing is computed or corrected,
with two exceptions that the contract asks for: a price is given per single unit, and a negative
charge or allowance changes its kind. A field stated twice with different values is not read.

XPaths in the evidence use the usual prefixes (``rsm``, ``ram``, ``udt``, ``cac``, ``cbc``,
``ubl``), bound to the namespaces of the document's own version.
"""

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from xml.parsers import expat

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    CurrencyCode,
    Evidence,
    EvidenceSource,
    Field,
    InvoiceDoc,
    InvoiceLine,
    Number,
    PartyFields,
    VatRow,
)
from bap.match.values import read_number

MAX_BYTES = 10 * 1024 * 1024
MAX_DEPTH = 100
MAX_DIGITS = 40


class UnreadableInvoice(ValueError):
    """The file cannot be read as an invoice."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --- Parsing ----------------------------------------------------------------------------------


def _clark(name: str) -> str:
    """expat gives ``uri}local``, ElementTree wants ``{uri}local``."""
    return "{" + name if "}" in name else name


def _parse(xml: bytes) -> ET.Element:
    if len(xml) > MAX_BYTES:
        raise UnreadableInvoice(f"the XML is larger than {MAX_BYTES} bytes")
    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    depth = 0

    def doctype(*_: object) -> None:
        # Raised before any entity is declared, so none is ever expanded or fetched.
        raise UnreadableInvoice("the XML declares a DTD")

    def start(tag: str, attributes: dict[str, str]) -> None:
        nonlocal depth
        depth += 1
        if depth > MAX_DEPTH:
            raise UnreadableInvoice(f"the XML is nested more than {MAX_DEPTH} deep")
        builder.start(_clark(tag), {_clark(k): v for k, v in attributes.items()})

    def end(tag: str) -> None:
        nonlocal depth
        depth -= 1
        builder.end(_clark(tag))

    parser.StartDoctypeDeclHandler = doctype
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(xml, True)
    except UnreadableInvoice:
        raise
    except (expat.ExpatError, LookupError, ValueError) as error:  # the last two: bad encoding
        raise UnreadableInvoice(f"malformed XML: {error}") from error
    return builder.close()


# --- Finding values ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Stated:
    """A piece of text in the document and where it is."""

    text: str
    xpath: str


@dataclass(frozen=True)
class _Node:
    element: ET.Element
    xpath: str
    namespaces: dict[str, str]

    def all(self, *steps: str) -> list["_Node"]:
        nodes: list[_Node] = [self]
        for step in steps:
            prefix, name = step.split(":")
            tag = f"{{{self.namespaces[prefix]}}}{name}"
            found: list[_Node] = []
            for node in nodes:
                children = node.element.findall(tag)
                for position, child in enumerate(children, 1):
                    index = f"[{position}]" if len(children) > 1 else ""
                    path = f"{node.xpath}/{step}{index}"
                    found.append(_Node(child, path, self.namespaces))
            nodes = found
        return nodes

    def texts(self, *steps: str) -> list[_Stated]:
        return [_Stated(n.element.text or "", n.xpath) for n in self.all(*steps)]

    def own(self) -> _Stated:
        return _Stated(self.element.text or "", self.xpath)

    def attribute(self, name: str) -> list[_Stated]:
        value = self.element.get(name)
        return [] if value is None else [_Stated(value, f"{self.xpath}/@{name}")]


def _read[T](
    stated: Iterable[_Stated], convert: Callable[[str], T | None]
) -> tuple[T | None, tuple[Evidence, ...]]:
    present = [s for s in stated if s.text.strip()]
    values = [convert(s.text.strip()) for s in present]
    value = values[0] if values and len(set(values)) == 1 else None
    evidence = tuple(
        Evidence(source=EvidenceSource.XML, xpath=s.xpath, text=s.text) for s in present
    )
    return value, evidence


def _decimal(text: str) -> Decimal | None:
    """The lexical form of ``xsd:decimal``: no exponent, no separators, no NaN. A number too
    long or too fine for any invoice is not read, as in the checks."""
    if not re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)", text, re.ASCII):
        return None
    # Before the Decimal is built: pydantic takes a huge one for infinity and raises.
    if sum(map(str.isdigit, text)) > MAX_DIGITS:
        return None
    return _bounded(Decimal(text))


def _bounded(value: Decimal | None) -> Decimal | None:
    return read_number(Field[Number](value=value))


def _iso_date(text: str) -> date | None:
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(Z|[+-]\d{2}:\d{2})?", text, re.ASCII)
    return _date(match[1]) if match else None


def _format_102(text: str) -> date | None:
    return _date(text) if re.fullmatch(r"\d{8}", text, re.ASCII) else None


def _date(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _string(stated: Iterable[_Stated]) -> Field[str]:
    value, evidence = _read(stated, str)
    return Field[str](value=value, evidence=evidence)


def _number(stated: Iterable[_Stated]) -> Field[Number]:
    value, evidence = _read(stated, _decimal)
    return Field[Number](value=value, evidence=evidence)


def _currency(stated: Iterable[_Stated]) -> Field[CurrencyCode]:
    value, evidence = _read(stated, lambda t: t if re.fullmatch("[A-Z]{3}", t) else None)
    return Field[CurrencyCode](value=value, evidence=evidence)


def _unit_price(price: list[_Stated], basis: list[_Stated]) -> Field[Number]:
    """The net price of one unit: the stated price over its base quantity (BT-149), if any."""
    amount, evidence = _read(price, _decimal)
    quantity, basis_evidence = _read(basis, _decimal)
    if not evidence or not basis_evidence:
        return Field[Number](value=amount, evidence=evidence)
    value = amount / quantity if amount is not None and quantity else None
    return Field[Number](value=_bounded(value), evidence=evidence + basis_evidence)


def _each_once(values: Iterable[Field[str]]) -> tuple[Field[str], ...]:
    """The read values, without repeats, in order of appearance. Blank elements are dropped."""
    found: dict[str, Field[str]] = {}
    for field in values:
        if field.value is not None:
            found.setdefault(field.value, field)
    return tuple(found.values())


def _label(text: list[_Stated], code: list[_Stated]) -> Field[str]:
    stated, coded = _string(text), _string(code)
    if not stated.evidence:
        return coded
    return Field[str](value=stated.value, evidence=stated.evidence + coded.evidence)


def _preceding(blocks: list[_Node], *numbers: tuple[str, ...]) -> Field[str]:
    """The numbers in the references to earlier invoices. A reference without one counts too."""
    if not blocks:
        return Field[str]()
    found = [_string([s]) for b in blocks for path in numbers for s in b.texts(*path)]
    value = ", ".join(dict.fromkeys(f.value for f in found if f.value is not None))
    return Field[str](value=value, evidence=tuple(e for f in found for e in f.evidence))


def _adjustment(
    charge: bool,
    label: list[_Stated],
    amount: list[_Stated],
    rate: list[_Stated],
    code: list[_Stated] | None = None,
) -> Adjustment:
    """``code`` is the UNTDID 7161 reason code. It is kept beside the text of the label, and is
    the label when there is no text."""
    stated = _number(amount)
    if stated.value is not None and stated.value < 0:
        # ``amount`` is never negative in the contract; the kind carries the sign.
        charge = not charge
        stated = Field[Number](value=-stated.value, evidence=stated.evidence)
    return Adjustment(
        kind=AdjustmentKind.CHARGE if charge else AdjustmentKind.ALLOWANCE,
        label=_label(label, code or []),
        amount=stated,
        vat_rate=_number(rate),
    )


def _is_charge(indicator: list[_Stated]) -> bool:
    values = {s.text.strip() for s in indicator}
    if values and values <= {"true", "1"}:
        return True
    if values and values <= {"false", "0"}:
        return False
    raise UnreadableInvoice("an allowance or charge does not say which of the two it is")


# --- Parties ----------------------------------------------------------------------------------

EU_VAT = re.compile(
    "(AT|BE|BG|CY|CZ|DE|DK|EE|EL|ES|FI|FR|HR|HU|IE|IT|LT|LU|LV|MT|NL|PL|PT|RO|SE|SI|SK)"
    "(?=(?:[A-Z]*[0-9]){7})[0-9A-Z]{8,12}"
)


def _luhn(digits: str) -> bool:
    """The check digit of SIREN and SIRET numbers."""
    total = sum(sum(divmod(int(d) * (1 + i % 2), 10)) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0


def _is_number(stated: _Stated, length: int) -> bool:
    """A SIREN (9 digits) or SIRET (14), by its form and check digit."""
    text = stated.text.strip()
    return re.fullmatch(rf"\d{{{length}}}", text, re.ASCII) is not None and _luhn(text)


def _party(
    name: list[_Stated],
    identifiers: list[_Node],
    registrations: list[_Node],
    taxes: list[tuple[str | None, _Node]],
    country: list[_Stated],
) -> PartyFields:
    """Identifiers are told apart by their scheme. Without one, only two cases are clear enough:
    a French company's legal registration number, and an EU VAT number in a tax registration.

    ``registrations`` are the legal registration identifiers, ``taxes`` the tax registration
    identifiers with their scheme.
    """

    def schemed(scheme: str) -> list[_Stated]:
        return [n.own() for n in identifiers + registrations if n.element.get("schemeID") == scheme]

    french = any(s.text.strip() == "FR" for s in country)

    def unschemed(length: int) -> list[_Stated]:
        return [
            n.own()
            for n in registrations
            if french and n.element.get("schemeID") is None and _is_number(n.own(), length)
        ]

    vat = [
        n.own()
        for scheme, n in taxes
        if (scheme in ("VA", "VAT"))
        or (scheme is None and EU_VAT.fullmatch((n.element.text or "").strip()))
    ]
    return PartyFields(
        name=_string(name),
        siren=_string(schemed("0002") or unschemed(9)),
        siret=_string(schemed("0009") or unschemed(14)),
        vat_id=_string(vat),
    )


# --- CII --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Cii:
    """The element names that differ between ZUGFeRD 1.0 and the later CII."""

    namespaces: dict[str, str]
    header: str
    transaction: str
    agreement: str
    settlement: str
    totals: str
    line_agreement: str
    line_delivery: str
    line_settlement: str
    line_totals: str
    order_id: str
    rate: str


_UN = "urn:un:unece:uncefact:data:standard:"
_CII_ROOT = f"{{{_UN}CrossIndustryInvoice:100}}CrossIndustryInvoice"
_CII = _Cii(
    namespaces={
        "rsm": f"{_UN}CrossIndustryInvoice:100",
        "ram": f"{_UN}ReusableAggregateBusinessInformationEntity:100",
        "udt": f"{_UN}UnqualifiedDataType:100",
    },
    header="rsm:ExchangedDocument",
    transaction="rsm:SupplyChainTradeTransaction",
    agreement="ram:ApplicableHeaderTradeAgreement",
    settlement="ram:ApplicableHeaderTradeSettlement",
    totals="ram:SpecifiedTradeSettlementHeaderMonetarySummation",
    line_agreement="ram:SpecifiedLineTradeAgreement",
    line_delivery="ram:SpecifiedLineTradeDelivery",
    line_settlement="ram:SpecifiedLineTradeSettlement",
    line_totals="ram:SpecifiedTradeSettlementLineMonetarySummation",
    order_id="ram:IssuerAssignedID",
    rate="ram:RateApplicablePercent",
)
_ZUGFERD_1_ROOT = "{urn:ferd:CrossIndustryDocument:invoice:1p0}CrossIndustryDocument"
_ZUGFERD_1 = _Cii(
    namespaces={
        "rsm": "urn:ferd:CrossIndustryDocument:invoice:1p0",
        "ram": f"{_UN}ReusableAggregateBusinessInformationEntity:12",
        "udt": f"{_UN}UnqualifiedDataType:15",
    },
    header="rsm:HeaderExchangedDocument",
    transaction="rsm:SpecifiedSupplyChainTradeTransaction",
    agreement="ram:ApplicableSupplyChainTradeAgreement",
    settlement="ram:ApplicableSupplyChainTradeSettlement",
    totals="ram:SpecifiedTradeSettlementMonetarySummation",
    line_agreement="ram:SpecifiedSupplyChainTradeAgreement",
    line_delivery="ram:SpecifiedSupplyChainTradeDelivery",
    line_settlement="ram:SpecifiedSupplyChainTradeSettlement",
    line_totals="ram:SpecifiedTradeSettlementMonetarySummation",
    order_id="ram:ID",
    rate="ram:ApplicablePercent",
)


def _is_vat(tax: _Node) -> bool:
    return all(s.text.strip() == "VAT" for s in tax.texts("ram:TypeCode"))


def _cii_party(agreements: list[_Node], tag: str) -> PartyFields:
    parties = [p for a in agreements for p in a.all(tag)]
    return _party(
        name=[s for p in parties for s in p.texts("ram:Name")],
        identifiers=[n for p in parties for t in ("ram:ID", "ram:GlobalID") for n in p.all(t)],
        registrations=[
            n for p in parties for n in p.all("ram:SpecifiedLegalOrganization", "ram:ID")
        ],
        taxes=[
            (n.element.get("schemeID"), n)
            for p in parties
            for n in p.all("ram:SpecifiedTaxRegistration", "ram:ID")
        ],
        country=[s for p in parties for s in p.texts("ram:PostalTradeAddress", "ram:CountryID")],
    )


def _cii_line(item: _Node, cii: _Cii) -> InvoiceLine:
    quantity = item.all(cii.line_delivery, "ram:BilledQuantity")
    price = (cii.line_agreement, "ram:NetPriceProductTradePrice")
    taxes = item.all(cii.line_settlement, "ram:ApplicableTradeTax")
    return InvoiceLine(
        article=_string(item.texts("ram:SpecifiedTradeProduct", "ram:SellerAssignedID")),
        description=_string(item.texts("ram:SpecifiedTradeProduct", "ram:Name")),
        quantity=_number(n.own() for n in quantity),
        unit=_string(s for n in quantity for s in n.attribute("unitCode")),
        unit_price=_unit_price(
            item.texts(*price, "ram:ChargeAmount"), item.texts(*price, "ram:BasisQuantity")
        ),
        vat_rate=_number(s for t in taxes if _is_vat(t) for s in t.texts(cii.rate)),
        net=_number(item.texts(cii.line_settlement, cii.line_totals, "ram:LineTotalAmount")),
        order_reference=_string(
            item.texts(cii.line_agreement, "ram:BuyerOrderReferencedDocument", cii.order_id)
        ),
    )


def _cii_lines(transaction: _Node, cii: _Cii) -> tuple[InvoiceLine, ...]:
    lines: list[InvoiceLine] = []
    for item in transaction.all("ram:IncludedSupplyChainTradeLineItem"):
        # ZUGFeRD EXTENDED: subtotals and remarks sit among the billed lines.
        status = item.texts("ram:AssociatedDocumentLineDocument", "ram:LineStatusReasonCode")
        if any(s.text.strip() in ("GROUP", "INFORMATION") for s in status):
            continue
        line = _cii_line(item, cii)
        if line != InvoiceLine():  # a line that holds only a note
            lines.append(line)
    return tuple(lines)


def _cii_adjustments(settlement: _Node, cii: _Cii) -> tuple[Adjustment, ...]:
    charges = [
        _adjustment(
            _is_charge(block.texts("ram:ChargeIndicator", "udt:Indicator")),
            block.texts("ram:Reason"),
            block.texts("ram:ActualAmount"),
            block.texts("ram:CategoryTradeTax", cii.rate),
            block.texts("ram:ReasonCode"),
        )
        for block in settlement.all("ram:SpecifiedTradeAllowanceCharge")
    ]
    # ZUGFeRD 1.0 and EXTENDED give freight its own element.
    freight = [
        _adjustment(
            True,
            block.texts("ram:Description"),
            block.texts("ram:AppliedAmount"),
            block.texts("ram:AppliedTradeTax", cii.rate),
        )
        for block in settlement.all("ram:SpecifiedLogisticsServiceCharge")
    ]
    return tuple(charges + freight)


def _one(nodes: list[_Node], name: str) -> _Node:
    if len(nodes) != 1:
        raise UnreadableInvoice(f"the invoice needs exactly one {name}, it has {len(nodes)}")
    return nodes[0]


def _read_cii(root: _Node, cii: _Cii) -> InvoiceDoc:
    header = _one(root.all(cii.header), cii.header)
    transaction = _one(root.all(cii.transaction), cii.transaction)
    agreements = transaction.all(cii.agreement)
    settlement = _one(transaction.all(cii.settlement), cii.settlement)
    issued = header.all("ram:IssueDateTime", "udt:DateTimeString")
    issue_date, date_evidence = _read(
        (n.own() for n in issued),
        _format_102 if any(n.element.get("format") == "102" for n in issued) else _iso_date,
    )
    currency = _currency(settlement.texts("ram:InvoiceCurrencyCode"))

    def total(name: str) -> list[_Node]:
        return settlement.all(cii.totals, name)

    vat_totals = total("ram:TaxTotalAmount")
    # A second total may state the VAT in the currency of the tax office (BT-111).
    in_currency = [n for n in vat_totals if n.element.get("currencyID") in (currency.value, None)]
    lines = _cii_lines(transaction, cii)
    header_orders = (
        s for a in agreements for s in a.texts("ram:BuyerOrderReferencedDocument", cii.order_id)
    )
    line_orders = (
        s
        for item in transaction.all("ram:IncludedSupplyChainTradeLineItem")
        for s in item.texts(cii.line_agreement, "ram:BuyerOrderReferencedDocument", cii.order_id)
    )
    accounts = settlement.all(
        "ram:SpecifiedTradeSettlementPaymentMeans", "ram:PayeePartyCreditorFinancialAccount"
    )
    return InvoiceDoc(
        document_type=_string(header.texts("ram:TypeCode")),
        number=_string(header.texts("ram:ID")),
        preceding_invoice=_preceding(
            settlement.all("ram:InvoiceReferencedDocument"),
            ("ram:IssuerAssignedID",),
            ("ram:ID",),  # ZUGFeRD 1.0
        ),
        issue_date=Field[date](value=issue_date, evidence=date_evidence),
        currency=currency,
        supplier=_cii_party(agreements, "ram:SellerTradeParty"),
        buyer=_cii_party(agreements, "ram:BuyerTradeParty"),
        order_references=_each_once(_string([s]) for s in [*header_orders, *line_orders]),
        lines=lines,
        adjustments=_cii_adjustments(settlement, cii),
        vat_table=tuple(
            VatRow(
                rate=_number(tax.texts(cii.rate)),
                base=_number(tax.texts("ram:BasisAmount")),
                tax=_number(tax.texts("ram:CalculatedAmount")),
            )
            for tax in settlement.all("ram:ApplicableTradeTax")
            if _is_vat(tax)
        ),
        total_net=_number(n.own() for n in total("ram:TaxBasisTotalAmount")),
        total_vat=_number(n.own() for n in in_currency or vat_totals),
        total_gross=_number(n.own() for n in total("ram:GrandTotalAmount")),
        ibans=_each_once(
            _string([s])
            for a in accounts
            for s in a.texts("ram:IBANID") + a.texts("ram:ProprietaryID")
        ),
    )


# --- UBL --------------------------------------------------------------------------------------

_UBL_NS = "urn:oasis:names:specification:ubl:schema:xsd:"
_UBL_ROOT = f"{{{_UBL_NS}Invoice-2}}Invoice"
_UBL = {
    "ubl": f"{_UBL_NS}Invoice-2",
    "cac": f"{_UBL_NS}CommonAggregateComponents-2",
    "cbc": f"{_UBL_NS}CommonBasicComponents-2",
}


def _ubl_party(root: _Node, tag: str) -> PartyFields:
    parties = root.all(tag, "cac:Party")
    names = [s for p in parties for s in p.texts("cac:PartyLegalEntity", "cbc:RegistrationName")]
    taxes: list[tuple[str | None, _Node]] = []
    for scheme_block in (b for p in parties for b in p.all("cac:PartyTaxScheme")):
        schemes = scheme_block.texts("cac:TaxScheme", "cbc:ID")
        scheme = schemes[0].text.strip().upper() if schemes else None
        taxes += [(scheme, n) for n in scheme_block.all("cbc:CompanyID")]
    return _party(
        name=names or [s for p in parties for s in p.texts("cac:PartyName", "cbc:Name")],
        identifiers=[n for p in parties for n in p.all("cac:PartyIdentification", "cbc:ID")],
        registrations=[n for p in parties for n in p.all("cac:PartyLegalEntity", "cbc:CompanyID")],
        taxes=taxes,
        country=[
            s
            for p in parties
            for s in p.texts("cac:PostalAddress", "cac:Country", "cbc:IdentificationCode")
        ],
    )


def _ubl_rate(owner: _Node, category: str) -> Field[Number]:
    return _number(owner.texts(category, "cbc:Percent") or owner.texts("cbc:Percent"))


def _ubl_line(item: _Node) -> InvoiceLine:
    quantity = item.all("cbc:InvoicedQuantity")
    return InvoiceLine(
        article=_string(item.texts("cac:Item", "cac:SellersItemIdentification", "cbc:ID")),
        description=_string(item.texts("cac:Item", "cbc:Name")),
        quantity=_number(n.own() for n in quantity),
        unit=_string(s for n in quantity for s in n.attribute("unitCode")),
        unit_price=_unit_price(
            item.texts("cac:Price", "cbc:PriceAmount"),
            item.texts("cac:Price", "cbc:BaseQuantity"),
        ),
        vat_rate=_number(item.texts("cac:Item", "cac:ClassifiedTaxCategory", "cbc:Percent")),
        net=_number(item.texts("cbc:LineExtensionAmount")),
        order_reference=_string(
            item.texts("cac:OrderLineReference", "cac:OrderReference", "cbc:ID")
        ),
    )


def _read_ubl(root: _Node) -> InvoiceDoc:
    currency = _currency(root.texts("cbc:DocumentCurrencyCode"))

    def in_currency(node: _Node) -> bool:
        return node.element.get("currencyID") in (currency.value, None)

    issue_date, date_evidence = _read(root.texts("cbc:IssueDate"), _iso_date)
    lines = tuple(_ubl_line(item) for item in root.all("cac:InvoiceLine"))
    header_orders = root.texts("cac:OrderReference", "cbc:ID")
    line_orders = [
        s
        for item in root.all("cac:InvoiceLine")
        for s in item.texts("cac:OrderLineReference", "cac:OrderReference", "cbc:ID")
    ]
    vat_totals = root.all("cac:TaxTotal", "cbc:TaxAmount")

    def total(name: str) -> Field[Number]:
        return _number(root.texts("cac:LegalMonetaryTotal", name))

    return InvoiceDoc(
        document_type=_string(root.texts("cbc:InvoiceTypeCode")),
        number=_string(root.texts("cbc:ID")),
        preceding_invoice=_preceding(
            root.all("cac:BillingReference"), ("cac:InvoiceDocumentReference", "cbc:ID")
        ),
        issue_date=Field[date](value=issue_date, evidence=date_evidence),
        currency=currency,
        supplier=_ubl_party(root, "cac:AccountingSupplierParty"),
        buyer=_ubl_party(root, "cac:AccountingCustomerParty"),
        order_references=_each_once(_string([s]) for s in [*header_orders, *line_orders]),
        lines=lines,
        adjustments=tuple(
            _adjustment(
                _is_charge(block.texts("cbc:ChargeIndicator")),
                block.texts("cbc:AllowanceChargeReason"),
                block.texts("cbc:Amount"),
                block.texts("cac:TaxCategory", "cbc:Percent"),
                block.texts("cbc:AllowanceChargeReasonCode"),
            )
            for block in root.all("cac:AllowanceCharge")
        ),
        vat_table=tuple(
            VatRow(
                rate=_ubl_rate(row, "cac:TaxCategory"),
                base=_number(row.texts("cbc:TaxableAmount")),
                tax=_number(row.texts("cbc:TaxAmount")),
            )
            for row in root.all("cac:TaxTotal", "cac:TaxSubtotal")
            if all(in_currency(n) for n in row.all("cbc:TaxAmount"))
            and all(
                s.text.strip() == "VAT"
                for s in row.texts("cac:TaxCategory", "cac:TaxScheme", "cbc:ID")
            )
        ),
        total_net=total("cbc:TaxExclusiveAmount"),
        total_vat=_number(n.own() for n in [n for n in vat_totals if in_currency(n)] or vat_totals),
        total_gross=total("cbc:TaxInclusiveAmount"),
        ibans=_each_once(
            _string([s])
            for s in root.texts("cac:PaymentMeans", "cac:PayeeFinancialAccount", "cbc:ID")
        ),
    )


def read_xml(xml: bytes) -> InvoiceDoc:
    """One invoice from CII or UBL 2.1 XML."""
    root = _parse(xml)
    if root.tag == _UBL_ROOT:
        return _read_ubl(_Node(root, "/ubl:Invoice", _UBL))
    if root.tag == _CII_ROOT:
        return _read_cii(_Node(root, "/rsm:CrossIndustryInvoice", _CII.namespaces), _CII)
    if root.tag == _ZUGFERD_1_ROOT:
        node = _Node(root, "/rsm:CrossIndustryDocument", _ZUGFERD_1.namespaces)
        return _read_cii(node, _ZUGFERD_1)
    raise UnreadableInvoice(f"not a CII or UBL invoice: the root element is {root.tag[:200]!r}")
