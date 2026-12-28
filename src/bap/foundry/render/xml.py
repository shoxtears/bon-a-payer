"""The XML of an invoice, in CII and in UBL 2.1, both after EN 16931.

A rate of 0% only occurs on goods from a supplier in another EU country. That is an
intra-Community supply, category K with VATEX-EU-IC. AE, the other reverse charge category, is
for domestic reverse charge and services.
"""

import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from bap.contracts import Adjustment, AdjustmentKind, Field, History, InvoiceDoc, PartyFields
from bap.foundry.kinds import CREDIT_NOTE_TITLE
from bap.foundry.render import content
from bap.foundry.unseen import look_of

GUIDELINE = "urn:cen.eu:en16931:2017"
EXEMPTION = "Intra-Community supply, Article 138 of Directive 2006/112/EC"
EXEMPTION_CODE = "VATEX-EU-IC"

CII = {
    "rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
}
UBL = {
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
}
UBL_ROOTS = {
    "inv": "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2",
    "cn": "urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2",
}
for _prefix, _uri in (CII | UBL | UBL_ROOTS).items():
    ET.register_namespace(_prefix, _uri)


def _add(parent: ET.Element, tag: str, text: str | None = None, **attributes: str) -> ET.Element:
    """A child such as ``ram:Name``."""
    prefix, name = tag.split(":")
    child = ET.SubElement(parent, f"{{{(CII | UBL)[prefix]}}}{name}", attributes)
    child.text = text
    return child


def _path(parent: ET.Element, *tags: str) -> ET.Element:
    for tag in tags:
        parent = _add(parent, tag)
    return parent


def _amount(value: Field[Decimal]) -> str:
    assert value.value is not None
    return f"{value.value:f}"


def _text(value: Field[str]) -> str:
    assert value.value is not None
    return value.value


def _category(rate: Field[Decimal]) -> str:
    return "K" if rate.value == 0 else "S"


def _sum(amounts: Iterator[Field[Decimal]]) -> Decimal:
    return sum((a.value or Decimal(0) for a in amounts), Decimal(0))


@dataclass(frozen=True)
class _Invoice:
    """What both syntaxes need."""

    doc: InvoiceDoc
    credit_note: bool
    issued: date
    due: date
    delivered: date
    seller: content.Address
    buyer: content.Address
    fallback_ids: tuple[str, str]
    """A supplier code (BT-29) for a supplier that states no identifier, and a tax reference
    (BT-32) for one that states no VAT number: EN 16931 wants them. Neither is a SIREN, a SIRET
    or a VAT number."""
    lines_total: Decimal
    charges: Decimal
    allowances: Decimal
    type_code: str
    notes: tuple[str, ...]
    settled: bool
    """Nothing is left to pay of the total (BT-113 and BT-115)."""

    @property
    def intra_community(self) -> bool:
        return any(row.rate.value == 0 for row in self.doc.vat_table)

    def adjustments(self) -> Iterator[tuple[Adjustment, bool]]:
        for a in self.doc.adjustments:
            yield a, a.kind is AdjustmentKind.CHARGE


def _invoice(history: History) -> _Invoice:
    doc = history.xml
    assert doc
    assert doc.issue_date.value
    issued = doc.issue_date.value
    credit_note = content.title(history) == CREDIT_NOTE_TITLE
    look = look_of(history)
    notes: list[str] = []
    if look:
        texts = (*look.top, *look.bottom, *filter(None, (look.stamp,)))
        notes = content.mentions(history, texts, f"{issued:%d/%m/%Y}")
    settled = bool(look and look.settled)
    seed = history.records.suppliers[0].supplier_id.removeprefix("SUP-")
    return _Invoice(
        doc=doc,
        credit_note=credit_note,
        issued=issued,
        due=issued if settled else content.due_date(history, issued),
        delivered=content.delivery_date(history, issued),
        seller=content.supplier_address(history),
        buyer=content.buyer_address(history, doc.buyer.siren.value),
        fallback_ids=(f"F{seed}", f"{int(seed):013d}"),
        lines_total=_sum(line.net for line in doc.lines),
        charges=_sum(a.amount for a in doc.adjustments if a.kind is AdjustmentKind.CHARGE),
        allowances=_sum(a.amount for a in doc.adjustments if a.kind is AdjustmentKind.ALLOWANCE),
        type_code="381" if credit_note else look.type_code if look else "380",
        notes=tuple(notes),
        settled=settled,
    )


def _serialise(root: ET.Element) -> bytes:
    ET.indent(root)
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True)


def _registration(party: PartyFields, fallback: tuple[str, str] | None) -> tuple[str, str] | None:
    """The VAT number, or else the fallback tax reference, with its scheme."""
    if party.vat_id.value:
        return party.vat_id.value, "VAT"
    return (fallback[1], "FC") if fallback else None


def _code(party: PartyFields, fallback: tuple[str, str] | None) -> str | None:
    """The fallback supplier code, when the party states no identifier at all."""
    stated = any(f.value for f in (party.siren, party.siret, party.vat_id))
    return fallback[0] if fallback and not stated else None


# --- CII --------------------------------------------------------------------------------------


def _cii_date(parent: ET.Element, value: date) -> None:
    _add(parent, "udt:DateTimeString", f"{value:%Y%m%d}", format="102")


def _cii_party(
    parent: ET.Element,
    party: PartyFields,
    address: content.Address,
    fallback: tuple[str, str] | None,
) -> None:
    code = _code(party, fallback)
    if code:
        _add(parent, "ram:ID", code)
    if party.siret.value:
        _add(parent, "ram:GlobalID", party.siret.value, schemeID="0009")
    _add(parent, "ram:Name", _text(party.name))
    if party.siren.value:
        legal = _add(parent, "ram:SpecifiedLegalOrganization")
        _add(legal, "ram:ID", party.siren.value, schemeID="0002")
    postal = _add(parent, "ram:PostalTradeAddress")
    _add(postal, "ram:PostcodeCode", address.postcode)
    _add(postal, "ram:LineOne", address.street)
    _add(postal, "ram:CityName", address.city)
    _add(postal, "ram:CountryID", address.country)
    registration = _registration(party, fallback)
    if registration:
        number, scheme = registration
        tax = _add(parent, "ram:SpecifiedTaxRegistration")
        _add(tax, "ram:ID", number, schemeID="VA" if scheme == "VAT" else scheme)


def cii(history: History) -> bytes:
    invoice = _invoice(history)
    doc = invoice.doc
    root = ET.Element(f"{{{CII['rsm']}}}CrossIndustryInvoice")
    context = _path(root, "rsm:ExchangedDocumentContext")
    _add(_add(context, "ram:GuidelineSpecifiedDocumentContextParameter"), "ram:ID", GUIDELINE)
    header = _add(root, "rsm:ExchangedDocument")
    _add(header, "ram:ID", _text(doc.number))
    _add(header, "ram:TypeCode", invoice.type_code)
    _cii_date(_add(header, "ram:IssueDateTime"), invoice.issued)
    for note in invoice.notes:
        _add(_add(header, "ram:IncludedNote"), "ram:Content", note)
    transaction = _add(root, "rsm:SupplyChainTradeTransaction")

    for position, line in enumerate(doc.lines, 1):
        item = _add(transaction, "ram:IncludedSupplyChainTradeLineItem")
        _add(_add(item, "ram:AssociatedDocumentLineDocument"), "ram:LineID", str(position))
        product = _add(item, "ram:SpecifiedTradeProduct")
        if line.article.value:
            _add(product, "ram:SellerAssignedID", line.article.value)
        _add(product, "ram:Name", _text(line.description))
        agreement = _add(item, "ram:SpecifiedLineTradeAgreement")
        if line.order_reference.value:
            order = _add(agreement, "ram:BuyerOrderReferencedDocument")
            _add(order, "ram:IssuerAssignedID", line.order_reference.value)
        price = _add(agreement, "ram:NetPriceProductTradePrice")
        _add(price, "ram:ChargeAmount", _amount(line.unit_price))
        delivery = _add(item, "ram:SpecifiedLineTradeDelivery")
        _add(delivery, "ram:BilledQuantity", _amount(line.quantity), unitCode=_text(line.unit))
        settlement = _add(item, "ram:SpecifiedLineTradeSettlement")
        tax = _add(settlement, "ram:ApplicableTradeTax")
        _add(tax, "ram:TypeCode", "VAT")
        _add(tax, "ram:CategoryCode", _category(line.vat_rate))
        _add(tax, "ram:RateApplicablePercent", _amount(line.vat_rate))
        total = _add(settlement, "ram:SpecifiedTradeSettlementLineMonetarySummation")
        _add(total, "ram:LineTotalAmount", _amount(line.net))

    agreement = _add(transaction, "ram:ApplicableHeaderTradeAgreement")
    seller = _add(agreement, "ram:SellerTradeParty")
    _cii_party(seller, doc.supplier, invoice.seller, invoice.fallback_ids)
    _cii_party(_add(agreement, "ram:BuyerTradeParty"), doc.buyer, invoice.buyer, None)
    if doc.order_references:
        order = _add(agreement, "ram:BuyerOrderReferencedDocument")
        _add(order, "ram:IssuerAssignedID", _text(doc.order_references[0]))

    delivery = _add(transaction, "ram:ApplicableHeaderTradeDelivery")
    ship_to = _path(delivery, "ram:ShipToTradeParty", "ram:PostalTradeAddress")
    _add(ship_to, "ram:CountryID", "FR")
    event = _add(delivery, "ram:ActualDeliverySupplyChainEvent")
    _cii_date(_add(event, "ram:OccurrenceDateTime"), invoice.delivered)

    settlement = _add(transaction, "ram:ApplicableHeaderTradeSettlement")
    _add(settlement, "ram:InvoiceCurrencyCode", _text(doc.currency))
    for iban in doc.ibans:
        means = _add(settlement, "ram:SpecifiedTradeSettlementPaymentMeans")
        _add(means, "ram:TypeCode", "30")
        account = _add(means, "ram:PayeePartyCreditorFinancialAccount")
        _add(account, "ram:IBANID", _text(iban))
    for row in doc.vat_table:
        tax = _add(settlement, "ram:ApplicableTradeTax")
        _add(tax, "ram:CalculatedAmount", _amount(row.tax))
        _add(tax, "ram:TypeCode", "VAT")
        if row.rate.value == 0:
            _add(tax, "ram:ExemptionReason", EXEMPTION)
        _add(tax, "ram:BasisAmount", _amount(row.base))
        _add(tax, "ram:CategoryCode", _category(row.rate))
        if row.rate.value == 0:
            _add(tax, "ram:ExemptionReasonCode", EXEMPTION_CODE)
        _add(tax, "ram:RateApplicablePercent", _amount(row.rate))
    for adjustment, charge in invoice.adjustments():
        block = _add(settlement, "ram:SpecifiedTradeAllowanceCharge")
        indicator = _add(block, "ram:ChargeIndicator")
        _add(indicator, "udt:Indicator", "true" if charge else "false")
        _add(block, "ram:ActualAmount", _amount(adjustment.amount))
        _add(block, "ram:Reason", _text(adjustment.label))
        tax = _add(block, "ram:CategoryTradeTax")
        _add(tax, "ram:TypeCode", "VAT")
        _add(tax, "ram:CategoryCode", _category(adjustment.vat_rate))
        _add(tax, "ram:RateApplicablePercent", _amount(adjustment.vat_rate))
    terms = _add(settlement, "ram:SpecifiedTradePaymentTerms")
    _cii_date(_add(terms, "ram:DueDateDateTime"), invoice.due)
    totals = _add(settlement, "ram:SpecifiedTradeSettlementHeaderMonetarySummation")
    _add(totals, "ram:LineTotalAmount", f"{invoice.lines_total:f}")
    if invoice.charges:
        _add(totals, "ram:ChargeTotalAmount", f"{invoice.charges:f}")
    if invoice.allowances:
        _add(totals, "ram:AllowanceTotalAmount", f"{invoice.allowances:f}")
    _add(totals, "ram:TaxBasisTotalAmount", _amount(doc.total_net))
    _add(totals, "ram:TaxTotalAmount", _amount(doc.total_vat), currencyID=_text(doc.currency))
    _add(totals, "ram:GrandTotalAmount", _amount(doc.total_gross))
    if invoice.settled:
        _add(totals, "ram:TotalPrepaidAmount", _amount(doc.total_gross))
        _add(totals, "ram:DuePayableAmount", "0.00")
    else:
        _add(totals, "ram:DuePayableAmount", _amount(doc.total_gross))
    return _serialise(root)


# --- UBL --------------------------------------------------------------------------------------


def _ubl_party(
    parent: ET.Element,
    party: PartyFields,
    address: content.Address,
    fallback: tuple[str, str] | None,
) -> None:
    element = _add(parent, "cac:Party")
    code = _code(party, fallback)
    if party.siret.value:
        identification = _add(element, "cac:PartyIdentification")
        _add(identification, "cbc:ID", party.siret.value, schemeID="0009")
    elif code:
        _add(_add(element, "cac:PartyIdentification"), "cbc:ID", code)
    postal = _add(element, "cac:PostalAddress")
    _add(postal, "cbc:StreetName", address.street)
    _add(postal, "cbc:CityName", address.city)
    _add(postal, "cbc:PostalZone", address.postcode)
    _add(_add(postal, "cac:Country"), "cbc:IdentificationCode", address.country)
    registration = _registration(party, fallback)
    if registration:
        tax = _add(element, "cac:PartyTaxScheme")
        _add(tax, "cbc:CompanyID", registration[0])
        _add(_add(tax, "cac:TaxScheme"), "cbc:ID", registration[1])
    legal = _add(element, "cac:PartyLegalEntity")
    _add(legal, "cbc:RegistrationName", _text(party.name))
    if party.siren.value:
        _add(legal, "cbc:CompanyID", party.siren.value, schemeID="0002")


def _ubl_category(parent: ET.Element, tag: str, rate: Field[Decimal], exempt: bool) -> None:
    category = _add(parent, tag)
    _add(category, "cbc:ID", _category(rate))
    _add(category, "cbc:Percent", _amount(rate))
    if exempt and rate.value == 0:
        _add(category, "cbc:TaxExemptionReasonCode", EXEMPTION_CODE)
        _add(category, "cbc:TaxExemptionReason", EXEMPTION)
    _add(_add(category, "cac:TaxScheme"), "cbc:ID", "VAT")


def ubl(history: History) -> bytes:
    invoice = _invoice(history)
    doc = invoice.doc
    money = {"currencyID": _text(doc.currency)}
    kind, namespace = (
        ("CreditNote", UBL_ROOTS["cn"]) if invoice.credit_note else ("Invoice", UBL_ROOTS["inv"])
    )
    root = ET.Element(f"{{{namespace}}}{kind}")
    _add(root, "cbc:CustomizationID", GUIDELINE)
    _add(root, "cbc:ID", _text(doc.number))
    _add(root, "cbc:IssueDate", invoice.issued.isoformat())
    if not invoice.credit_note:
        _add(root, "cbc:DueDate", invoice.due.isoformat())
    _add(root, f"cbc:{kind}TypeCode", invoice.type_code)
    if invoice.notes:  # EN 16931 allows one note in UBL
        _add(root, "cbc:Note", " ".join(invoice.notes))
    _add(root, "cbc:DocumentCurrencyCode", _text(doc.currency))
    if doc.order_references:
        _add(_add(root, "cac:OrderReference"), "cbc:ID", _text(doc.order_references[0]))
    seller = _add(root, "cac:AccountingSupplierParty")
    _ubl_party(seller, doc.supplier, invoice.seller, invoice.fallback_ids)
    _ubl_party(_add(root, "cac:AccountingCustomerParty"), doc.buyer, invoice.buyer, None)
    delivery = _add(root, "cac:Delivery")
    _add(delivery, "cbc:ActualDeliveryDate", invoice.delivered.isoformat())
    country = _path(delivery, "cac:DeliveryLocation", "cac:Address", "cac:Country")
    _add(country, "cbc:IdentificationCode", "FR")
    for iban in doc.ibans:
        means = _add(root, "cac:PaymentMeans")
        _add(means, "cbc:PaymentMeansCode", "30")
        _add(_add(means, "cac:PayeeFinancialAccount"), "cbc:ID", _text(iban))
    if invoice.credit_note:  # a credit note has no DueDate element
        terms = _add(root, "cac:PaymentTerms")
        _add(terms, "cbc:Note", f"Due {invoice.due.isoformat()}")
    for adjustment, charge in invoice.adjustments():
        block = _add(root, "cac:AllowanceCharge")
        _add(block, "cbc:ChargeIndicator", "true" if charge else "false")
        _add(block, "cbc:AllowanceChargeReason", _text(adjustment.label))
        _add(block, "cbc:Amount", _amount(adjustment.amount), **money)
        _ubl_category(block, "cac:TaxCategory", adjustment.vat_rate, exempt=False)
    tax_total = _add(root, "cac:TaxTotal")
    _add(tax_total, "cbc:TaxAmount", _amount(doc.total_vat), **money)
    for row in doc.vat_table:
        subtotal = _add(tax_total, "cac:TaxSubtotal")
        _add(subtotal, "cbc:TaxableAmount", _amount(row.base), **money)
        _add(subtotal, "cbc:TaxAmount", _amount(row.tax), **money)
        _ubl_category(subtotal, "cac:TaxCategory", row.rate, exempt=True)
    totals = _add(root, "cac:LegalMonetaryTotal")
    _add(totals, "cbc:LineExtensionAmount", f"{invoice.lines_total:f}", **money)
    _add(totals, "cbc:TaxExclusiveAmount", _amount(doc.total_net), **money)
    _add(totals, "cbc:TaxInclusiveAmount", _amount(doc.total_gross), **money)
    if invoice.allowances:
        _add(totals, "cbc:AllowanceTotalAmount", f"{invoice.allowances:f}", **money)
    if invoice.charges:
        _add(totals, "cbc:ChargeTotalAmount", f"{invoice.charges:f}", **money)
    if invoice.settled:
        _add(totals, "cbc:PrepaidAmount", _amount(doc.total_gross), **money)
        _add(totals, "cbc:PayableAmount", "0.00", **money)
    else:
        _add(totals, "cbc:PayableAmount", _amount(doc.total_gross), **money)

    quantity_tag = "cbc:CreditedQuantity" if invoice.credit_note else "cbc:InvoicedQuantity"
    for position, line in enumerate(doc.lines, 1):
        item = _add(root, f"cac:{kind}Line")
        _add(item, "cbc:ID", str(position))
        _add(item, quantity_tag, _amount(line.quantity), unitCode=_text(line.unit))
        _add(item, "cbc:LineExtensionAmount", _amount(line.net), **money)
        if line.order_reference.value:
            order = _add(item, "cac:OrderLineReference")
            _add(order, "cbc:LineID", "NA")  # the invoice does not say which line of the order
            _add(_add(order, "cac:OrderReference"), "cbc:ID", line.order_reference.value)
        product = _add(item, "cac:Item")
        _add(product, "cbc:Name", _text(line.description))
        if line.article.value:
            _add(_add(product, "cac:SellersItemIdentification"), "cbc:ID", line.article.value)
        _ubl_category(product, "cac:ClassifiedTaxCategory", line.vat_rate, exempt=False)
        price = _add(item, "cac:Price")
        _add(price, "cbc:PriceAmount", _amount(line.unit_price), **money)
    return _serialise(root)
