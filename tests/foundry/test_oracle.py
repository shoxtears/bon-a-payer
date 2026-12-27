"""The limits of the policy, on one small world built by hand."""

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytest

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    BankAccount,
    CatalogueEntry,
    Company,
    Field,
    FileFormat,
    GoodsReceipt,
    History,
    InvoiceDoc,
    InvoiceLine,
    Number,
    OrderLine,
    OrderStatus,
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
from bap.foundry import oracle

DAY = date(2026, 3, 20)
ORDERED = date(2026, 3, 2)
IBAN = "FR1420041010050500013M02606"


def _text(value: str) -> Field[str]:
    return Field[str](value=value)


def _num(value: str | Decimal) -> Field[Number]:
    return Field[Number](value=Decimal(value))


def _doc(
    quantity: str = "10",
    price: str = "10.00",
    *,
    charges: tuple[str, ...] = (),
    line_off: str = "0",
    net_off: str = "0",
    base_off: str = "0",
    tax_off: str = "0",
    vat_off: str = "0",
    gross_off: str = "0",
) -> InvoiceDoc:
    """One line at 20%. Each ``*_off`` breaks one equation and keeps the later ones."""
    cent = Decimal("0.01")
    line = (Decimal(quantity) * Decimal(price)).quantize(cent, ROUND_HALF_UP) + Decimal(line_off)
    net = line + sum(map(Decimal, charges), Decimal(0)) + Decimal(net_off)
    base = net - Decimal(net_off) + Decimal(base_off)
    tax = (base * Decimal("0.2")).quantize(cent, ROUND_HALF_UP) + Decimal(tax_off)
    vat = tax + Decimal(vat_off)
    return InvoiceDoc(
        number=_text("FA-2026-0042"),
        issue_date=Field[date](value=DAY),
        currency=_text("EUR"),
        supplier=PartyFields(name=_text("Comptoir Brobac SAS"), siren=_text("012345674")),
        buyer=PartyFields(name=_text("Maison Vasseur")),
        order_references=(_text("PO-1"),),
        lines=(
            InvoiceLine(
                article=_text("A1"),
                description=_text("Farine"),
                quantity=_num(quantity),
                unit_price=_num(price),
                vat_rate=_num("20"),
                net=_num(line),
            ),
        ),
        adjustments=tuple(
            Adjustment(kind=AdjustmentKind.CHARGE, amount=_num(c), vat_rate=_num("20"))
            for c in charges
        ),
        vat_table=(VatRow(rate=_num("20"), base=_num(base), tax=_num(tax)),),
        total_net=_num(net),
        total_vat=_num(vat),
        total_gross=_num(net + vat + Decimal(gross_off)),
        ibans=(_text(IBAN),),
    )


def _history(
    doc: InvoiceDoc,
    *,
    unit: Unit = Unit.PIECE,
    accepted: str = "1000",
    order_price: str | None = "10.00",
    account: BankAccount | None = None,
    catalogue_until: date | None = None,
    earlier: tuple[RegisteredInvoice, ...] = (),
) -> History:
    entry = CatalogueEntry(
        supplier_id="S1",
        article="A1",
        description="Farine",
        unit=unit,
        unit_price=Decimal("10.00"),
        vat_rate=Decimal(20),
        valid_from=date(2026, 1, 1),
        valid_to=catalogue_until,
    )
    catalogue = (entry,)
    if catalogue_until:
        later = {
            "unit_price": Decimal("20.00"),
            "valid_from": catalogue_until + timedelta(days=1),
            "valid_to": None,
        }
        catalogue = (entry, entry.model_copy(update=later))
    order = PurchaseOrder(
        number="PO-1",
        supplier_id="S1",
        ordered_on=ORDERED,
        status=OrderStatus.OPEN,
        lines=(
            OrderLine(
                article="A1",
                description="Farine",
                unit=unit,
                quantity=Decimal(accepted),
                unit_price=None if order_price is None else Decimal(order_price),
            ),
        ),
    )
    receipt = GoodsReceipt(
        number="GR-1",
        order_number="PO-1",
        received_on=ORDERED,
        lines=(ReceiptLine(article="A1", accepted=Decimal(accepted)),),
    )
    supplier = SupplierRecord(
        supplier_id="S1",
        company=Company(name="Comptoir Brobac SAS", siren="012345674"),
        accounts=(account or BankAccount(iban=IBAN, valid_from=date(2025, 1, 1)),),
    )
    records = Records(
        buyer=Company(name="Maison Vasseur", siren="048151623"),
        suppliers=(supplier,),
        catalogue=catalogue,
        orders=(order,),
        receipts=(receipt,),
        invoices=earlier,
    )
    return History(
        history_id="H",
        seed=0,
        received_on=DAY,
        records=records,
        page=doc,
        xml=None,
        file_format=FileFormat.PDF,
        layout="L01",
        billed_orders=("PO-1",),
    )


def _broken(history: History) -> tuple[str, ...]:
    return oracle(history).broken_rules


def _earlier(number: str, quantity: str, gross: str) -> RegisteredInvoice:
    line = RegisteredLine(
        order_number="PO-1",
        article="A1",
        quantity=Decimal(quantity),
        unit_price=Decimal("10.00"),
    )
    return RegisteredInvoice(
        number=number,
        supplier_id="S1",
        issue_date=ORDERED,
        total_gross=Decimal(gross),
        lines=(line,),
    )


def _account(start: int = -100, end: int | None = None, verified: bool = True) -> BankAccount:
    return BankAccount(
        iban=IBAN,
        valid_from=DAY + timedelta(days=start),
        valid_to=None if end is None else DAY + timedelta(days=end),
        verified=verified,
    )


def _empty_rate(doc: InvoiceDoc, base: str = "0") -> InvoiceDoc:
    empty = VatRow(rate=_num("0"), base=_num(base), tax=_num("0"))
    return doc.model_copy(update={"vat_table": (*doc.vat_table, empty)})


LIMITS: list[tuple[str, History, History, str]] = [
    ("price 2%", _history(_doc(price="10.20")), _history(_doc(price="10.21")), "R5"),
    (
        "total excess 50.00",
        _history(_doc("250", "10.20")),
        _history(_doc("250.05", "10.20"), unit=Unit.KILOGRAM),
        "R5",
    ),
    (
        "charges 25.00",
        _history(_doc(charges=("20.00", "5.00"))),
        _history(_doc(charges=("20.00", "5.01"))),
        "R5",
    ),
    (
        "call-off catalogue price on the order date",
        _history(_doc(price="10.20"), order_price=None, catalogue_until=ORDERED),
        _history(_doc(price="10.21"), order_price=None, catalogue_until=ORDERED),
        "R5",
    ),
    ("pieces", _history(_doc("10"), accepted="10"), _history(_doc("11"), accepted="10"), "R4"),
    (
        "measured 1%",
        _history(_doc("101.000"), unit=Unit.KILOGRAM, accepted="100"),
        _history(_doc("101.001"), unit=Unit.KILOGRAM, accepted="100"),
        "R4",
    ),
    (
        "with earlier invoices",
        _history(_doc("6"), accepted="10", earlier=(_earlier("X1", "4", "48.00"),)),
        _history(_doc("7"), accepted="10", earlier=(_earlier("X1", "4", "48.00"),)),
        "R4",
    ),
    ("quantity above zero", _history(_doc("1")), _history(_doc("0")), "R4"),
    ("price not negative", _history(_doc(price="0")), _history(_doc(price="-0.01")), "R5"),
    ("line net", _history(_doc(line_off="0.01")), _history(_doc(line_off="0.02")), "R6"),
    ("total net", _history(_doc(net_off="-0.01")), _history(_doc(net_off="-0.02")), "R6"),
    ("VAT base", _history(_doc(base_off="0.01")), _history(_doc(base_off="0.02")), "R6"),
    ("VAT tax", _history(_doc(tax_off="0.01")), _history(_doc(tax_off="0.02")), "R6"),
    ("total VAT", _history(_doc(vat_off="0.01")), _history(_doc(vat_off="0.02")), "R6"),
    (
        "total VAT, an empty rate in the VAT table adds nothing",
        _history(_empty_rate(_doc(vat_off="0.01"))),
        _history(_empty_rate(_doc(vat_off="0.02"))),
        "R6",
    ),
    (
        "a VAT rate of no line has no base",
        _history(_empty_rate(_doc())),
        _history(_empty_rate(_doc(), base="0.01")),
        "R6",
    ),
    ("total gross", _history(_doc(gross_off="0.01")), _history(_doc(gross_off="0.02")), "R6"),
    (
        "account valid from",
        _history(_doc(), account=_account(start=0)),
        _history(_doc(), account=_account(start=1)),
        "R7",
    ),
    (
        "account valid to",
        _history(_doc(), account=_account(end=0)),
        _history(_doc(), account=_account(end=-1)),
        "R7",
    ),
    (
        "account verified",
        _history(_doc(), account=_account()),
        _history(_doc(), account=_account(verified=False)),
        "R7",
    ),
    (
        "invoice number",
        _history(_doc(), earlier=(_earlier("FA20260043", "1", "1.00"),)),
        _history(_doc(), earlier=(_earlier("fa 2026/0042", "1", "1.00"),)),
        "R8",
    ),
    (
        "second delivery covered",
        _history(_doc(), accepted="20", earlier=(_earlier("X1", "10", "120.00"),)),
        _history(_doc(), accepted="19", earlier=(_earlier("X1", "10", "120.00"),)),
        "R8",
    ),
]


def test_oracle_limits() -> None:
    for name, at, over, rule in LIMITS:
        assert _broken(at) == (), name
        assert rule in _broken(over), name


def test_price_below_the_agreed_one_is_accepted() -> None:
    assert _broken(_history(_doc(price="1.00"))) == ()


def test_halves_of_a_hybrid_invoice_must_agree() -> None:
    history = _history(_doc())
    page = history.page
    assert page is not None
    silent = page.model_copy(update={"ibans": (), "order_references": ()})
    both = history.model_copy(update={"page": silent, "xml": page})
    assert _broken(both) == ()
    other = page.model_copy(update={"number": _text("FA-2026-0043")})
    assert _broken(both.model_copy(update={"xml": other})) == ("R9",)


def test_oracle_ignores_the_ground_truth_labels() -> None:
    history = _history(_doc())
    relabelled = history.model_copy(update={"seed": 9, "layout": "S01", "tags": ("problem:x",)})
    assert oracle(relabelled) == oracle(history)


def test_parties() -> None:
    doc = _doc()
    stranger = doc.model_copy(update={"buyer": PartyFields(name=_text("Autre Maison"))})
    assert _broken(_history(stranger)) == ("R2",)
    by_name = PartyFields(name=_text("comptoir BROBAC, S.A.S."))
    assert _broken(_history(doc.model_copy(update={"supplier": by_name}))) == ()
    wrong = PartyFields(name=_text("Comptoir Brobac SAS"), siret=_text("99999999900011"))
    assert _broken(_history(doc.model_copy(update={"supplier": wrong}))) == ("R2",)
    short = PartyFields(name=_text("Comptoir Brobac SAS"), siret=_text("012345674ABC"))
    assert _broken(_history(doc.model_copy(update={"supplier": short}))) == ("R2",)


def _with_twin_order(history: History, accepted: str) -> History:
    """A second open order for the same article, with its own receipt."""
    records = history.records
    twin = records.orders[0].model_copy(update={"number": "PO-2"})
    receipt = records.receipts[0].model_copy(
        update={
            "number": "GR-2",
            "order_number": "PO-2",
            "lines": (ReceiptLine(article="A1", accepted=Decimal(accepted)),),
        }
    )
    records = records.model_copy(
        update={"orders": (*records.orders, twin), "receipts": (*records.receipts, receipt)}
    )
    return history.model_copy(update={"records": records})


@pytest.mark.parametrize("stated", [(), ("PO-9",)], ids=["no number", "unknown number"])
def test_two_fitting_sets_are_held(stated: tuple[str, ...]) -> None:
    doc = _doc().model_copy(update={"order_references": tuple(map(_text, stated))})
    assert _broken(_history(doc)) == ()
    assert _broken(_with_twin_order(_history(doc), "1000")) == ("R3",)
    # The twin received too little to cover the invoice, so only one set fits.
    assert _broken(_with_twin_order(_history(doc), "9")) == ()


def test_a_named_order_needs_no_search() -> None:
    assert _broken(_with_twin_order(_history(_doc()), "1000")) == ()


def test_total_vat_without_a_table_uses_the_lines() -> None:
    bare = {"vat_table": ()}
    assert _broken(_history(_doc(vat_off="0.01").model_copy(update=bare))) == ()
    assert _broken(_history(_doc(vat_off="0.02").model_copy(update=bare))) == ("R6",)
