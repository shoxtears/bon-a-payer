"""Hand-made books and invoices for the order search."""

from datetime import date
from decimal import Decimal
from io import BytesIO

from reportlab.pdfgen.canvas import Canvas

from bap.contracts import (
    Company,
    Field,
    GoodsReceipt,
    InvoiceDoc,
    InvoiceLine,
    OrderLine,
    OrderStatus,
    PartyFields,
    PurchaseOrder,
    ReceiptLine,
    Records,
    SupplierRecord,
    Unit,
)

SUPPLIER = "F001"
SIREN = "552100554"


def order(
    number: str,
    lines: dict[str, str],
    *,
    supplier: str = SUPPLIER,
    status: OrderStatus = OrderStatus.OPEN,
    price: str = "2.00",
) -> PurchaseOrder:
    return PurchaseOrder(
        number=number,
        supplier_id=supplier,
        ordered_on=date(2026, 5, 1),
        status=status,
        lines=tuple(
            OrderLine(
                article=article,
                description=f"Article {article}",
                unit=Unit.PIECE,
                quantity=Decimal(quantity),
                unit_price=Decimal(price),
            )
            for article, quantity in lines.items()
        ),
    )


def receipt(number: str, of: str, lines: dict[str, str], day: int = 20) -> GoodsReceipt:
    return GoodsReceipt(
        number=number,
        order_number=of,
        received_on=date(2026, 5, day),
        lines=tuple(ReceiptLine(article=a, accepted=Decimal(q)) for a, q in lines.items()),
    )


def books(orders: tuple[PurchaseOrder, ...], receipts: tuple[GoodsReceipt, ...] = ()) -> Records:
    supplier = SupplierRecord(
        supplier_id=SUPPLIER, company=Company(name="Ateliers Durand SA", siren=SIREN)
    )
    return Records(
        buyer=Company(name="Maison Vasseur", siren="048151625"),
        suppliers=(supplier,),
        catalogue=(),
        orders=orders,
        receipts=receipts,
    )


def invoice(lines: dict[str, str], *stated: str, price: str = "2.00") -> InvoiceDoc:
    return InvoiceDoc(
        number=Field(value="FA-77"),
        issue_date=Field(value=date(2026, 6, 1)),
        supplier=PartyFields(name=Field(value="Ateliers Durand SA"), siren=Field(value=SIREN)),
        order_references=tuple(Field[str](value=n) for n in stated),
        lines=tuple(
            InvoiceLine(
                article=Field(value=article),
                description=Field(value=f"Article {article}"),
                quantity=Field(value=Decimal(quantity)),
                unit_price=Field(value=Decimal(price)),
                net=Field(value=Decimal(quantity) * Decimal(price)),
            )
            for article, quantity in lines.items()
        ),
    )


def pdf(*lines: str) -> bytes:
    """A one page PDF with a text layer."""
    buffer = BytesIO()
    canvas = Canvas(buffer)
    for i, line in enumerate(lines):
        canvas.drawString(72, 720 - 20 * i, line)
    canvas.save()
    return buffer.getvalue()
