"""One case per row and column of the table in part 2 of the policy."""

from datetime import date
from decimal import Decimal

import pytest
from worlds import (
    IBAN,
    OTHER_IBAN,
    RECEIVED,
    SUPPLIER,
    books,
    charge,
    day,
    earlier,
    entry,
    invoice,
    line,
    num,
    order,
    receipt,
    results,
    status,
    text,
)

from bap.contracts import (
    BankAccount,
    BindingStatus,
    CheckName,
    CheckStatus,
    FieldBinding,
    InvoiceDoc,
    InvoiceReading,
    LinkSource,
    OrderLink,
    OrderStatus,
    PartyFields,
    VatRow,
)
from bap.match import run_checks

OK, FAILED, MISSING = CheckStatus.CONFIRMED, CheckStatus.FAILED, CheckStatus.MISSING
NA = CheckStatus.NOT_APPLICABLE
LINK = OrderLink(order_numbers=("PO-2026-001",), source=LinkSource.FUZZY)


def test_a_clean_invoice_in_check_order() -> None:
    found = run_checks(InvoiceReading(page=invoice()), books(), RECEIVED)
    assert [r.name for r in found] == list(CheckName)
    for result in found:
        expected = NA if result.name is CheckName.XML_MATCHES_PAGE else OK
        assert result.status is expected, result.reason
        assert result.reason


# order_link


@pytest.mark.parametrize(
    "bad",
    [
        order().model_copy(update={"status": OrderStatus.CLOSED}),
        order().model_copy(update={"status": OrderStatus.CANCELLED}),
        order(supplier_id="S2"),
        order(article="B-1", description="Other"),
    ],
)
def test_order_link_failed(bad: object) -> None:
    records = books().model_copy(update={"orders": (bad,)})
    assert status(CheckName.ORDER_LINK, records=records) is FAILED


def test_order_link_missing_without_a_known_order() -> None:
    assert status(CheckName.ORDER_LINK, invoice(orders=())) is MISSING
    assert status(CheckName.ORDER_LINK, invoice(orders=("PO-9",))) is MISSING


def test_order_link_missing_for_an_unreplaced_unknown_number() -> None:
    doc = invoice(orders=("PO-2026-001", "PO-9"))
    assert status(CheckName.ORDER_LINK, doc) is MISSING
    assert status(CheckName.ORDER_LINK, doc, link=LINK) is OK


def test_order_link_unknown_number_hides_an_article_on_no_order() -> None:
    doc = invoice((line(article="B-1"),), orders=("PO-2026-001", "PO-9"))
    assert status(CheckName.ORDER_LINK, doc) is MISSING
    assert status(CheckName.ORDER_LINK, doc, link=LINK) is FAILED


def test_order_link_missing_for_a_line_without_code_and_description() -> None:
    doc = invoice((line(), line(article=None, description=None)))
    assert status(CheckName.ORDER_LINK, doc) is MISSING


def test_order_search_supplies_the_order() -> None:
    assert status(CheckName.ORDER_LINK, invoice(orders=()), link=LINK) is OK


def test_order_number_on_a_line_is_a_stated_number() -> None:
    doc = invoice((line(order="po 2026 001"),), orders=())
    assert status(CheckName.ORDER_LINK, doc) is OK


# receipt and quantity


def test_receipt_failed_without_any_accepted_quantity() -> None:
    assert status(CheckName.RECEIPT, records=books(receipts=())) is FAILED
    assert status(CheckName.RECEIPT, records=books(receipts=(receipt("0"),))) is FAILED


@pytest.mark.parametrize("name", [CheckName.RECEIPT, CheckName.QUANTITY, CheckName.PRICE])
def test_order_based_checks_missing(name: CheckName) -> None:
    assert status(name, invoice(orders=())) is MISSING
    assert status(name, invoice((line(article="B-1"),))) is MISSING
    assert status(name, invoice((line(article=None, description="Unknown thing"),))) is MISSING


def test_quantity_failed_over_the_accepted_quantity() -> None:
    records = books(invoices=(earlier(quantity="91"),))
    assert status(CheckName.QUANTITY, records=records) is FAILED


def test_quantity_adds_up_the_lines_of_an_article() -> None:
    doc = invoice((line(quantity="60"), line(article=None, quantity="41")))
    assert status(CheckName.QUANTITY, doc) is FAILED


def test_quantity_counts_all_billed_orders_together() -> None:
    records = books(
        orders=(order(), order("PO-2")),
        receipts=(receipt("60"), receipt("60", number="PO-2")),
    )
    doc = invoice((line(quantity="120"),), orders=("PO-2026-001", "PO-2"))
    assert status(CheckName.QUANTITY, doc, records) is OK


@pytest.mark.parametrize("quantity", ["-1000", "0"])
def test_a_return_line_cannot_hide_an_excess(quantity: str) -> None:
    # 1,010 pieces at the full price and 1,000 taken back at a low one: 10 pieces were accepted
    doc = invoice((line(quantity="1010"), line(quantity="-1000", price="0.10")))
    assert status(CheckName.QUANTITY, doc) is FAILED
    single = invoice((line(), line(quantity=quantity, price="0.10")))
    assert status(CheckName.QUANTITY, single) is FAILED


def test_quantity_missing_when_not_read() -> None:
    assert status(CheckName.QUANTITY, invoice((line(quantity=None, net="1"),))) is MISSING


def test_quantity_failed_wins_over_missing() -> None:
    doc = invoice((line(quantity="101"), line(quantity=None, net="1")))
    assert status(CheckName.QUANTITY, doc) is FAILED


def test_an_unread_order_number_cannot_fail_the_order_based_checks() -> None:
    doc = invoice((line(quantity="120", price="3"),), orders=("PO-2026-001", None))
    found = results(doc)
    for name in (CheckName.ORDER_LINK, CheckName.QUANTITY, CheckName.PRICE):
        assert found[name].status is MISSING, name


# price


@pytest.mark.parametrize(
    "doc",
    [
        invoice((line(price="2.60"),)),
        invoice((line(), line(quantity="1", price="-0.01"))),
        invoice(adjustments=(charge("26"),)),
        invoice().model_copy(update={"currency": text("USD")}),
    ],
)
def test_price_failed(doc: InvoiceDoc) -> None:
    assert status(CheckName.PRICE, doc) is FAILED


def test_price_reason_names_the_compared_values() -> None:
    reason = results(invoice((line(), line(price="2.60"))))[CheckName.PRICE].reason
    assert reason == "Line 2 (A-77310): billed 2.60 EUR, agreed 2.52 EUR, limit 2.5704 EUR"


@pytest.mark.parametrize(
    "doc",
    [
        invoice((line(price=None, net=None),)),
        invoice((line(quantity=None, net="1"),)),
        invoice().model_copy(update={"currency": text(None)}),
        invoice(adjustments=(charge(None),)),
    ],
)
def test_price_missing(doc: InvoiceDoc) -> None:
    assert status(CheckName.PRICE, doc) is MISSING


def test_price_missing_without_an_agreed_price() -> None:
    records = books(orders=(order(price=None),), catalogue=())
    assert status(CheckName.PRICE, records=records) is MISSING


def test_call_off_order_takes_the_catalogue_price_of_the_order_date() -> None:
    old = entry("2.52").model_copy(update={"valid_to": date(2026, 11, 1)})
    new = entry("2.00").model_copy(update={"valid_from": date(2026, 11, 2)})
    records = books(orders=(order(price=None),), catalogue=(old, new))
    assert status(CheckName.PRICE, records=records) is OK


def test_highest_agreed_price_counts() -> None:
    records = books(
        orders=(order(), order("PO-2", price="3.00")),
        receipts=(receipt(), receipt(number="PO-2")),
    )
    doc = invoice((line(price="3.00"),), orders=("PO-2026-001", "PO-2"))
    assert status(CheckName.PRICE, doc, records) is OK


def test_a_price_of_an_order_without_receipts_is_not_owed() -> None:
    records = books(orders=(order(), order("PO-2", price="3.00")))
    doc = invoice((line(price="3.00"),), orders=("PO-2026-001", "PO-2"))
    assert status(CheckName.PRICE, doc, records) is FAILED


def test_price_below_the_agreed_one() -> None:
    assert status(CheckName.PRICE, invoice((line(price="0.01"),))) is OK


def test_unit_price_derived_from_the_net_amount() -> None:
    assert status(CheckName.PRICE, invoice((line(price=None, net="25.20"),))) is OK
    assert status(CheckName.PRICE, invoice((line(price=None, net="26.00"),))) is FAILED


# tax


@pytest.mark.parametrize(
    "doc",
    [
        invoice((line(rate="10"),)),
        invoice((line(net="30.00"),)),
        invoice(adjustments=(charge("5", rate="10"),)),
        invoice().model_copy(update={"total_net": num("30")}),
        invoice().model_copy(update={"total_vat": num("3")}),
        invoice().model_copy(update={"total_gross": num("40")}),
    ],
)
def test_tax_failed(doc: InvoiceDoc) -> None:
    assert status(CheckName.TAX, doc) is FAILED


@pytest.mark.parametrize(
    "doc",
    [
        invoice((line(rate=None),)),
        invoice((line(net=None),)),
        invoice().model_copy(update={"total_net": num(None)}),
        invoice().model_copy(update={"total_vat": num(None)}),
        invoice().model_copy(update={"total_gross": num(None)}),
        invoice().model_copy(update={"issue_date": day(None)}),
    ],
)
def test_tax_missing(doc: InvoiceDoc) -> None:
    assert status(CheckName.TAX, doc) is MISSING


def test_tax_missing_for_an_article_outside_the_catalogue() -> None:
    assert status(CheckName.TAX, records=books(catalogue=())) is MISSING


def test_tax_uses_the_catalogue_rate_of_the_issue_date() -> None:
    reduced = entry(rate="5.5")
    records = books(catalogue=(reduced,))
    assert status(CheckName.TAX, invoice((line(rate="5.50"),)), records) is OK


@pytest.mark.parametrize(("base", "tax"), [("0.01", "5000.00"), ("0.00", "0.01")])
def test_a_vat_row_at_a_rate_of_no_line_must_be_empty(base: str, tax: str) -> None:
    doc = invoice()
    row = VatRow(rate=num("50000000"), base=num(base), tax=num(tax))
    vat, gross = doc.total_vat.value, doc.total_gross.value
    assert vat is not None
    assert gross is not None
    padded = doc.model_copy(
        update={
            "vat_table": (*doc.vat_table, row),
            "total_vat": num(vat + Decimal(tax)),
            "total_gross": num(gross + Decimal(tax)),
        }
    )
    assert status(CheckName.TAX, padded) is FAILED


def test_total_vat_without_a_table_uses_lines_and_extras() -> None:
    doc = invoice().model_copy(update={"vat_table": ()})
    assert status(CheckName.TAX, doc) is OK
    with_freight = invoice(adjustments=(charge("10"),)).model_copy(update={"vat_table": ()})
    assert status(CheckName.TAX, with_freight) is OK
    wrong = with_freight.model_copy(update={"total_vat": num("5.04"), "total_gross": num("40.24")})
    assert status(CheckName.TAX, wrong) is FAILED


# bank_account


@pytest.mark.parametrize(
    "account",
    [
        BankAccount(iban=OTHER_IBAN, valid_from=date(2025, 1, 1)),
        BankAccount(iban=IBAN, valid_from=date(2025, 1, 1), verified=False),
        BankAccount(iban=IBAN, valid_from=date(2026, 12, 21)),
        BankAccount(iban=IBAN, valid_from=date(2025, 1, 1), valid_to=date(2026, 12, 19)),
    ],
)
def test_bank_account_failed(account: BankAccount) -> None:
    assert status(CheckName.BANK_ACCOUNT, records=books(accounts=(account,))) is FAILED


def test_bank_account_valid_on_its_first_and_last_day() -> None:
    account = BankAccount(iban=IBAN, valid_from=RECEIVED, valid_to=RECEIVED)
    assert status(CheckName.BANK_ACCOUNT, records=books(accounts=(account,))) is OK


def test_bank_account_missing() -> None:
    assert status(CheckName.BANK_ACCOUNT, invoice().model_copy(update={"ibans": ()})) is MISSING
    unread = invoice().model_copy(update={"ibans": (text(IBAN), text(None))})
    assert status(CheckName.BANK_ACCOUNT, unread) is MISSING


# xml_matches_page


def test_xml_matches_page_not_applicable() -> None:
    assert status(CheckName.XML_MATCHES_PAGE) is NA
    assert status(CheckName.XML_MATCHES_PAGE, reading=InvoiceReading(xml=invoice())) is NA


def hybrid(page: InvoiceDoc, xml: InvoiceDoc | None = None) -> CheckStatus:
    reading = InvoiceReading(page=page, xml=xml or invoice())
    return status(CheckName.XML_MATCHES_PAGE, reading=reading)


@pytest.mark.parametrize(
    "change",
    [
        {"number": text("FA-2026/0043")},
        {"issue_date": day(date(2026, 1, 1))},
        {"currency": text("CHF")},
        {"supplier": PartyFields(siren=text("111111111"))},
        {"buyer": PartyFields(vat_id=text("FR00111111111"))},
        {"order_references": (text("PO-2"),)},
        {"ibans": (text(OTHER_IBAN),)},
        {"ibans": (text(IBAN), text(OTHER_IBAN))},
        {"total_net": num("25.21")},
        {"total_vat": num("5.05")},
        {"total_gross": num("30.25")},
        {"lines": ()},
        {"lines": (line(article="B-1"),)},
        {"lines": (line(quantity="11"),)},
        {"lines": (line(price="2.53"),)},
        {"lines": (line(net="25.21"),)},
    ],
)
def test_xml_matches_page_failed(change: dict[str, object]) -> None:
    assert hybrid(invoice().model_copy(update=change)) is FAILED


@pytest.mark.parametrize(
    "change",
    [{"number": text(None)}, {"issue_date": day(None)}, {"total_gross": num(None)}],
)
def test_xml_matches_page_missing(change: dict[str, object]) -> None:
    assert hybrid(invoice().model_copy(update=change)) is MISSING


def test_a_value_shown_in_one_half_only_is_no_disagreement() -> None:
    page = invoice().model_copy(
        update={"currency": text(None), "ibans": (), "total_vat": num(None)}
    )
    assert hybrid(page) is OK


def test_values_come_from_the_xml() -> None:
    reading = InvoiceReading(page=invoice((line(price="9"),)), xml=invoice())
    assert status(CheckName.PRICE, reading=reading) is OK


# binding


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        (BindingStatus.OK, OK),
        (BindingStatus.WRONG_FIELD, FAILED),
        (BindingStatus.CONFLICT, FAILED),
        (BindingStatus.NOT_FOUND, MISSING),
    ],
)
def test_binding(verdict: BindingStatus, expected: CheckStatus) -> None:
    bindings = (FieldBinding(path="total_gross", status=verdict),)
    reading = InvoiceReading(page=invoice(), bindings=bindings)
    assert status(CheckName.BINDING, reading=reading) is expected


def test_binding_not_applicable_for_xml_only() -> None:
    assert status(CheckName.BINDING, reading=InvoiceReading(xml=invoice())) is NA


# identity


def with_supplier(**fields: str) -> InvoiceDoc:
    supplier = PartyFields(**{key: text(value) for key, value in fields.items()})
    return invoice().model_copy(update={"supplier": supplier})


def with_buyer(**fields: str) -> InvoiceDoc:
    buyer = PartyFields(**{key: text(value) for key, value in fields.items()})
    return invoice().model_copy(update={"buyer": buyer})


@pytest.mark.parametrize(
    "doc",
    [
        with_supplier(siren="111111111", name=SUPPLIER.name),
        with_supplier(siret="11111111100011", siren="552081317"),
        with_supplier(siret="552081317ABC"),
        with_supplier(vat_id="FR00111111111"),
        with_supplier(name="Someone Else"),
        with_buyer(siren="111111111"),
        with_buyer(name="Maison Vassal"),
    ],
)
def test_identity_failed(doc: InvoiceDoc) -> None:
    assert status(CheckName.IDENTITY, doc) is FAILED


@pytest.mark.parametrize("doc", [with_supplier(name=SUPPLIER.name), with_supplier(), with_buyer()])
def test_identity_missing(doc: InvoiceDoc) -> None:
    assert status(CheckName.IDENTITY, doc) is MISSING


@pytest.mark.parametrize(
    "doc",
    [
        with_supplier(siret="552 081 317 00012"),
        with_supplier(siren="552081317", name="Durand Déco"),
        with_buyer(name="MAISON VASSEUR"),
        with_buyer(siret="73282932000010"),
    ],
)
def test_identity_confirmed(doc: InvoiceDoc) -> None:
    assert status(CheckName.IDENTITY, doc) is OK


# no_duplicate


def test_same_number_is_a_duplicate_even_with_another_amount() -> None:
    records = books(invoices=(earlier(number="fa 2026 0042", quantity="1", gross="1"),))
    assert status(CheckName.NO_DUPLICATE, records=records) is FAILED


def test_same_goods_under_a_new_number() -> None:
    records = books(receipts=(receipt("19"),), invoices=(earlier(gross="30.24"),))
    assert status(CheckName.NO_DUPLICATE, records=records) is FAILED


def test_two_regular_deliveries() -> None:
    records = books(receipts=(receipt("20"),), invoices=(earlier(gross="30.24"),))
    assert status(CheckName.NO_DUPLICATE, records=records) is OK


def test_receipts_of_the_orders_of_both_invoices_decide() -> None:
    records = books(
        orders=(order(), order("PO-2")),
        receipts=(receipt("10"), receipt("10", number="PO-2")),
        invoices=(earlier(gross="30.24", order_number="PO-2"),),
    )
    assert status(CheckName.NO_DUPLICATE, records=records) is OK


def test_no_duplicate_missing() -> None:
    assert status(CheckName.NO_DUPLICATE, invoice().model_copy(update={"number": text(None)})) is (
        MISSING
    )
    records = books(invoices=(earlier(gross="30.24"),))
    assert status(CheckName.NO_DUPLICATE, invoice(orders=()), records) is MISSING
    unread = invoice().model_copy(update={"total_gross": num(None)})
    assert status(CheckName.NO_DUPLICATE, unread, records) is MISSING


def test_tax_cannot_fail_when_no_line_was_read() -> None:
    assert status(CheckName.TAX, invoice().model_copy(update={"lines": ()})) is MISSING
    bare = invoice().model_copy(update={"lines": (), "vat_table": ()})
    assert status(CheckName.TAX, bare) is MISSING


def test_a_name_of_punctuation_only_was_not_read() -> None:
    assert status(CheckName.IDENTITY, with_buyer(name="-/.")) is MISSING
    assert status(CheckName.IDENTITY, with_supplier(name=" . ")) is MISSING


def test_a_total_excess_with_an_unread_order_number_is_missing() -> None:
    doc = invoice((line(quantity="3000", price="2.54"),), orders=("PO-2026-001", None))
    assert status(CheckName.PRICE, doc, books(receipts=(receipt("3000"),))) is MISSING
