"""Books and invoices that satisfy every rule by construction."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_DOWN, Decimal

from hypothesis import strategies as st
from worlds import BUYER, IBAN, RECEIVED, SUPPLIER, cent, day, num, text

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    BankAccount,
    CatalogueEntry,
    GoodsReceipt,
    InvoiceDoc,
    InvoiceLine,
    InvoiceReading,
    OrderLine,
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

NOUNS = ("Boîte carton", "Ruban adhésif", "Étiquette kraft", "Film étirable")


@dataclass(frozen=True)
class World:
    reading: InvoiceReading
    records: Records


@dataclass(frozen=True)
class Item:
    code: str
    name: str
    unit: Unit
    agreed: Decimal
    rate: Decimal
    call_off: bool


def money(low: int, high: int) -> st.SearchStrategy[Decimal]:
    return st.integers(low, high).map(lambda cents: Decimal(cents).scaleb(-2))


@st.composite
def worlds(draw: st.DrawFn) -> World:
    order_numbers = [f"PO-2026-{i:03}" for i in range(draw(st.integers(1, 2)))]
    items = [
        Item(
            code=f"ART-{i}",
            name=NOUNS[i],
            unit=draw(st.sampled_from(Unit)),
            agreed=draw(money(50, 2000)),
            rate=Decimal(draw(st.sampled_from(["20", "10", "5.5", "2.1", "0"]))),
            call_off=draw(st.booleans()),
        )
        for i in range(draw(st.integers(1, 4)))
    ]

    orders: list[PurchaseOrder] = []
    receipts: list[GoodsReceipt] = []
    registered: list[RegisteredLine] = []
    lines: list[InvoiceLine] = []
    homes = {item.code: order_numbers[i % len(order_numbers)] for i, item in enumerate(items)}
    # every stated order must hold at least one billed article
    order_numbers = sorted(set(homes.values()))
    with_code = draw(st.booleans())
    line_refs = draw(st.booleans())
    excess_left = Decimal("50")
    for item in items:
        home = homes[item.code]
        quantity = Decimal(draw(st.integers(1, 40)))
        before = Decimal(draw(st.integers(0, 10)))
        if before:
            registered.append(
                RegisteredLine(
                    order_number=home, article=item.code, quantity=before, unit_price=item.agreed
                )
            )
        highest = (item.agreed * Decimal("1.02")).quantize(Decimal("0.01"), ROUND_DOWN)
        price = draw(money(1, int(highest * 100)))
        if (price - item.agreed) * quantity > excess_left:
            price = item.agreed
        excess_left -= max(Decimal(0), (price - item.agreed) * quantity)
        parts = [quantity]
        if quantity > 1 and draw(st.booleans()):
            parts = [Decimal(1), quantity - 1]
        for part in parts:
            lines.append(
                InvoiceLine(
                    article=text(item.code if with_code else None),
                    description=text(f"  {item.name.upper()} " if with_code else item.name),
                    quantity=num(part),
                    unit=text(item.unit.value),
                    unit_price=num(price),
                    vat_rate=num(item.rate),
                    net=num(cent(part * price)),
                    order_reference=text(home.lower() if line_refs else None),
                )
            )
    for number in order_numbers:
        mine = [item for item in items if homes[item.code] == number]
        orders.append(
            PurchaseOrder(
                number=number,
                supplier_id="S1",
                ordered_on=date(2026, 10, 1),
                lines=tuple(
                    OrderLine(
                        article=item.code,
                        description=item.name,
                        unit=item.unit,
                        quantity=Decimal(50),
                        unit_price=None if item.call_off else item.agreed,
                    )
                    for item in mine
                ),
            )
        )
        receipts.append(
            GoodsReceipt(
                number=f"GR-{number}",
                order_number=number,
                received_on=date(2026, 11, 1),
                lines=tuple(ReceiptLine(article=item.code, accepted=Decimal(50)) for item in mine),
            )
        )

    adjustments = tuple(
        Adjustment(
            kind=draw(st.sampled_from(AdjustmentKind)),
            label=text("Port"),
            amount=num(draw(money(0, 1200))),
            vat_rate=num(draw(st.sampled_from([item.rate for item in items]))),
        )
        for _ in range(draw(st.integers(0, 2)))
    )
    bases: dict[Decimal, Decimal] = {}
    total = Decimal(0)
    for item_line in lines:
        rate, net = item_line.vat_rate.value, item_line.net.value
        assert rate is not None
        assert net is not None
        bases[rate] = bases.get(rate, Decimal(0)) + net
        total += net
    for extra in adjustments:
        rate, amount = extra.vat_rate.value, extra.amount.value
        assert rate is not None
        assert amount is not None
        signed = amount if extra.kind is AdjustmentKind.CHARGE else -amount
        bases[rate] += signed
        total += signed
    taxes = {rate: cent(base * rate / 100) for rate, base in bases.items()}
    vat = sum(taxes.values(), Decimal(0))
    table = tuple(
        VatRow(rate=num(rate), base=num(base), tax=num(taxes[rate])) for rate, base in bases.items()
    )
    # without a table the policy takes the base from the lines alone
    if not adjustments and draw(st.booleans()):
        table = ()

    identifiers: dict[str, str] = draw(
        st.sampled_from(
            [
                {"siren": "552081317", "vat_id": "FR03 552 081 317"},
                {"siret": "55208131700013", "vat_id": "FR03552081317"},
                {"siren": "552 081 317", "siret": "55208131700013"},
            ]
        )
    )
    # a trading name is only used with two identifiers: with none left the name decides
    supplier_name = draw(st.sampled_from([SUPPLIER.name, "ateliers durand", "Durand Déco"]))
    doc = InvoiceDoc(
        number=text(f"F-{draw(st.integers(100, 999))}"),
        issue_date=day(RECEIVED - timedelta(days=draw(st.integers(0, 30)))),
        currency=text("EUR"),
        supplier=PartyFields(
            name=text(supplier_name),
            **{key: text(value) for key, value in identifiers.items()},
        ),
        buyer=PartyFields(
            name=text("Maison Vasseur"), siren=text(BUYER.siren), vat_id=text(BUYER.vat_id)
        ),
        # with two orders each number is also in the header, so one unread value hides none
        order_references=tuple(text(n) for n in order_numbers)
        if len(order_numbers) > 1 or not line_refs or draw(st.booleans())
        else (),
        lines=tuple(lines),
        adjustments=adjustments,
        vat_table=table,
        total_net=num(total),
        total_vat=num(vat),
        total_gross=num(total + vat),
        ibans=(text("FR76 3000 6000 0112 3456 7890 189"),),
    )

    invoices: list[RegisteredInvoice] = []
    if registered:
        # sometimes the same total as this invoice: the receipts then cover two deliveries
        gross = draw(st.sampled_from([total + vat, total + vat + 1]))
        invoices.append(
            RegisteredInvoice(
                number="F-1",
                supplier_id="S1",
                issue_date=date(2026, 11, 2),
                total_gross=gross,
                lines=tuple(registered),
            )
        )
    records = Records(
        buyer=BUYER,
        suppliers=(
            SupplierRecord(
                supplier_id="S1",
                company=SUPPLIER,
                accounts=(BankAccount(iban=IBAN, valid_from=date(2026, 1, 1)),),
            ),
        ),
        catalogue=tuple(
            CatalogueEntry(
                supplier_id="S1",
                article=item.code,
                description=item.name,
                unit=item.unit,
                unit_price=item.agreed,
                vat_rate=item.rate,
                valid_from=date(2026, 1, 1),
            )
            for item in items
        ),
        orders=tuple(orders),
        receipts=tuple(receipts),
        invoices=tuple(invoices),
    )
    halves = draw(st.sampled_from(["page", "xml", "both"]))
    reading = InvoiceReading(
        page=doc.model_copy(update={"document_type": text("Facture")}) if halves != "xml" else None,
        xml=doc.model_copy(update={"document_type": text("380")}) if halves != "page" else None,
    )
    return World(reading=reading, records=records)
