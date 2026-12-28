"""The small books of the ERP and the invoices that the runs send.

A run gives its invoice a new number, so that each run has its own business key. The checks on
an invoice are recorded as confirmed, except in the runs with a rival invoice: there the real
checks run against the ERP (``chaos.steps``).
"""

from datetime import date
from decimal import Decimal

from bap.contracts import (
    BankAccount,
    CatalogueEntry,
    CheckName,
    CheckResult,
    CheckStatus,
    Company,
    Field,
    GoodsReceipt,
    InvoiceDoc,
    InvoiceLine,
    OrderLine,
    PartyFields,
    PurchaseOrder,
    ReceiptLine,
    Records,
    SupplierRecord,
    Unit,
    VatRow,
)
from bap.workflow.steps import Recorded

SUPPLIER = "F001"
PRICE = Decimal("0.12")
# Four invoices taken in turn. Any of them can be billed twice within the 600 accepted.
QUANTITIES = (25, 50, 100, 200)
# With a rival: two of the first are more than was accepted; the second shares its number and
# stays within it, so that only the number can give it away.
CONTESTED = 350
SAME_NUMBER = 200
ACCEPTED = 600


def books() -> Records:
    return Records(
        buyer=Company(name="Atelier Martin", siren="552100554", address="1 rue Haute, Lyon"),
        suppliers=(
            SupplierRecord(
                supplier_id=SUPPLIER,
                company=Company(name="Visserie Durand", siren="732829320", vat_id="FR44732829320"),
                accounts=(
                    BankAccount(iban="FR1420041010050500013M02606", valid_from=date(2026, 1, 1)),
                ),
            ),
        ),
        catalogue=(
            CatalogueEntry(
                supplier_id=SUPPLIER,
                article="VIS-8",
                description="Vis inox 8 mm",
                unit=Unit.PIECE,
                unit_price=PRICE,
                vat_rate=Decimal("20"),
                valid_from=date(2026, 1, 1),
            ),
        ),
        orders=(
            PurchaseOrder(
                number="CDE-1",
                supplier_id=SUPPLIER,
                ordered_on=date(2026, 11, 3),
                lines=(
                    OrderLine(
                        article="VIS-8",
                        description="Vis inox 8 mm",
                        unit=Unit.PIECE,
                        quantity=Decimal("1000"),
                        unit_price=PRICE,
                    ),
                ),
            ),
        ),
        receipts=(
            GoodsReceipt(
                number="BR-1",
                order_number="CDE-1",
                received_on=date(2026, 11, 10),
                lines=(ReceiptLine(article="VIS-8", accepted=Decimal(ACCEPTED)),),
            ),
        ),
        invoices=(),
    )


def recorded(number: str, billed: int, *, review_first: bool) -> Recorded:
    """What the reading and judging steps answer for an invoice of ``billed`` screws."""
    supplier = books().suppliers[0]
    buyer = books().buyer
    quantity = Decimal(billed)
    net = (quantity * PRICE).quantize(Decimal("0.01"))
    vat = (net * Decimal("0.2")).quantize(Decimal("0.01"))
    doc = InvoiceDoc(
        document_type=Field(value="380"),
        number=Field(value=number),
        issue_date=Field(value=date(2026, 12, 1)),
        currency=Field(value="EUR"),
        supplier=PartyFields(
            name=Field(value=supplier.company.name),
            siren=Field(value=supplier.company.siren),
            vat_id=Field(value=supplier.company.vat_id),
        ),
        buyer=PartyFields(name=Field(value=buyer.name), siren=Field(value=buyer.siren)),
        ibans=(Field[str](value=supplier.accounts[0].iban),),
        order_references=(Field[str](value="CDE-1"),),
        lines=(
            InvoiceLine(
                article=Field(value="VIS-8"),
                quantity=Field(value=quantity),
                unit_price=Field(value=PRICE),
                vat_rate=Field(value=Decimal("20")),
                net=Field(value=net),
            ),
        ),
        vat_table=(
            VatRow(rate=Field(value=Decimal("20")), base=Field(value=net), tax=Field(value=vat)),
        ),
        total_net=Field(value=net),
        total_vat=Field(value=vat),
        total_gross=Field(value=net + vat),
    )
    checks = tuple(
        CheckResult(
            name=name,
            status=CheckStatus.FAILED
            if review_first and name is CheckName.BANK_ACCOUNT
            else CheckStatus.CONFIRMED,
            reason="recorded",
        )
        for name in CheckName
    )
    return Recorded(supplier_id=SUPPLIER, xml=doc, checks=checks)
