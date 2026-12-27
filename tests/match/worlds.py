"""A small set of books and an invoice builder for the hand-written cases."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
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
    InvoiceReading,
    Number,
    OrderLine,
    OrderLink,
    PartyFields,
    PurchaseOrder,
    ReceiptLine,
    Records,
    RegisteredInvoice,
    RegisteredLine,
    SupplierRecord,
    Unit,
    VatRow,
)
from bap.match import run_checks

RECEIVED = date(2026, 12, 20)
ISSUED = date(2026, 12, 15)
IBAN = "FR7630006000011234567890189"
OTHER_IBAN = "DE89370400440532013000"
CODE = "A-77310"
WHAT = "Boîte carton, 30x20"
BUYER = Company(name="Maison Vasseur SAS", siren="732829320", vat_id="FR44732829320")
SUPPLIER = Company(name="Ateliers Durand SARL", siren="552081317", vat_id="FR03552081317")


def text(value: str | None) -> Field[str]:
    return Field[str](value=value)


def num(value: str | Decimal | None) -> Field[Number]:
    return Field[Number](value=None if value is None else Decimal(value))


def day(value: date | None) -> Field[date]:
    return Field[date](value=value)


def cent(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def line(
    article: str | None = CODE,
    description: str | None = WHAT,
    quantity: str | None = "10",
    price: str | None = "2.52",
    rate: str | None = "20",
    net: str | None = "auto",
    order: str | None = None,
) -> InvoiceLine:
    if net == "auto":
        net = None
        if quantity is not None and price is not None:
            net = str(cent(Decimal(quantity) * Decimal(price)))
    return InvoiceLine(
        article=text(article),
        description=text(description),
        quantity=num(quantity),
        unit_price=num(price),
        vat_rate=num(rate),
        net=num(net),
        order_reference=text(order),
    )


def charge(amount: str | None, rate: str | None = "20") -> Adjustment:
    return Adjustment(kind=AdjustmentKind.CHARGE, amount=num(amount), vat_rate=num(rate))


def allowance(amount: str | None, rate: str | None = "20") -> Adjustment:
    return Adjustment(kind=AdjustmentKind.ALLOWANCE, amount=num(amount), vat_rate=num(rate))


def party(company: Company) -> PartyFields:
    return PartyFields(
        name=text(company.name), siren=text(company.siren), vat_id=text(company.vat_id)
    )


def invoice(
    lines: tuple[InvoiceLine, ...] = (),
    adjustments: tuple[Adjustment, ...] = (),
    orders: tuple[str | None, ...] = ("PO-2026-001",),
) -> InvoiceDoc:
    """An invoice whose totals and VAT table follow from its lines."""
    lines = lines or (line(),)
    bases: dict[Decimal, Decimal] = {}
    for item in lines:
        if item.vat_rate.value is not None:
            rate = item.vat_rate.value
            bases[rate] = bases.get(rate, Decimal(0)) + (item.net.value or Decimal(0))
    total = sum((item.net.value or Decimal(0) for item in lines), Decimal(0))
    for extra in adjustments:
        sign = 1 if extra.kind is AdjustmentKind.CHARGE else -1
        amount = sign * (extra.amount.value or Decimal(0))
        total += amount
        if extra.vat_rate.value is not None:
            rate = extra.vat_rate.value
            bases[rate] = bases.get(rate, Decimal(0)) + amount
    taxes = {rate: cent(base * rate / 100) for rate, base in bases.items()}
    vat = sum(taxes.values(), Decimal(0))
    return InvoiceDoc(
        document_type=text("Facture"),
        number=text("FA-2026/0042"),
        issue_date=day(ISSUED),
        currency=text("EUR"),
        supplier=party(SUPPLIER),
        buyer=party(BUYER),
        order_references=tuple(text(o) for o in orders),
        lines=lines,
        adjustments=adjustments,
        vat_table=tuple(
            VatRow(rate=num(r), base=num(b), tax=num(taxes[r])) for r, b in bases.items()
        ),
        total_net=num(total),
        total_vat=num(vat),
        total_gross=num(total + vat),
        ibans=(text(IBAN),),
    )


def order(
    number: str = "PO-2026-001",
    price: str | None = "2.52",
    unit: Unit = Unit.PIECE,
    article: str = CODE,
    description: str = WHAT,
    supplier_id: str = "S1",
) -> PurchaseOrder:
    return PurchaseOrder(
        number=number,
        supplier_id=supplier_id,
        ordered_on=date(2026, 11, 1),
        lines=(
            OrderLine(
                article=article,
                description=description,
                unit=unit,
                quantity=Decimal(100),
                unit_price=None if price is None else Decimal(price),
            ),
        ),
    )


def receipt(
    accepted: str = "100", number: str = "PO-2026-001", article: str = CODE
) -> GoodsReceipt:
    return GoodsReceipt(
        number=f"GR-{number}",
        order_number=number,
        received_on=date(2026, 12, 1),
        lines=(ReceiptLine(article=article, accepted=Decimal(accepted)),),
    )


def entry(
    price: str = "2.52", rate: str = "20", article: str = CODE, description: str = WHAT
) -> CatalogueEntry:
    return CatalogueEntry(
        supplier_id="S1",
        article=article,
        description=description,
        unit=Unit.PIECE,
        unit_price=Decimal(price),
        vat_rate=Decimal(rate),
        valid_from=date(2026, 1, 1),
    )


def earlier(
    number: str = "FA-2026/0001",
    quantity: str = "10",
    gross: str = "99.99",
    order_number: str = "PO-2026-001",
    article: str = CODE,
) -> RegisteredInvoice:
    return RegisteredInvoice(
        number=number,
        supplier_id="S1",
        issue_date=date(2026, 12, 1),
        total_gross=Decimal(gross),
        lines=(
            RegisteredLine(
                order_number=order_number,
                article=article,
                quantity=Decimal(quantity),
                unit_price=Decimal("2.52"),
            ),
        ),
    )


def books(
    orders: tuple[PurchaseOrder, ...] | None = None,
    receipts: tuple[GoodsReceipt, ...] | None = None,
    invoices: tuple[RegisteredInvoice, ...] = (),
    catalogue: tuple[CatalogueEntry, ...] | None = None,
    accounts: tuple[BankAccount, ...] | None = None,
) -> Records:
    if accounts is None:
        accounts = (BankAccount(iban=IBAN, valid_from=date(2025, 1, 1)),)
    return Records(
        buyer=BUYER,
        suppliers=(SupplierRecord(supplier_id="S1", company=SUPPLIER, accounts=accounts),),
        catalogue=(entry(),) if catalogue is None else catalogue,
        orders=(order(),) if orders is None else orders,
        receipts=(receipt(),) if receipts is None else receipts,
        invoices=invoices,
    )


def results(
    doc: InvoiceDoc | None = None,
    records: Records | None = None,
    link: OrderLink | None = None,
    reading: InvoiceReading | None = None,
) -> dict[CheckName, CheckResult]:
    reading = reading or InvoiceReading(page=doc or invoice())
    found = run_checks(reading, records or books(), RECEIVED, link)
    return {result.name: result for result in found}


def status(
    name: CheckName,
    doc: InvoiceDoc | None = None,
    records: Records | None = None,
    link: OrderLink | None = None,
    reading: InvoiceReading | None = None,
) -> CheckStatus:
    return results(doc, records, link, reading)[name].status
