"""Every numeric tolerance: confirmed at the limit, failed one step beyond."""

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st
from worlds import (
    books,
    charge,
    earlier,
    entry,
    invoice,
    line,
    num,
    order,
    receipt,
    results,
    status,
)

from bap.contracts import CheckName, CheckStatus, InvoiceDoc, InvoiceReading, Unit, VatRow

OK, FAILED = CheckStatus.CONFIRMED, CheckStatus.FAILED
STEP = Decimal("0.0001")
prices = st.decimals(min_value="0.01", max_value="500", places=2)


@given(prices)
def test_price_two_percent(agreed: Decimal) -> None:
    records = books(orders=(order(price=str(agreed)),))
    limit = agreed * Decimal("1.02")
    at = invoice((line(quantity="1", price=str(limit)),))
    over = invoice((line(quantity="1", price=str(limit + STEP)),))
    assert status(CheckName.PRICE, at, records) is OK
    assert status(CheckName.PRICE, over, records) is FAILED


@pytest.mark.parametrize(("net", "expected"), [("153.00", OK), ("153.01", FAILED)])
def test_price_two_percent_with_a_derived_price(net: str, expected: CheckStatus) -> None:
    records = books(orders=(order(price="3"),), receipts=(receipt("100"),))
    doc = invoice((line(quantity="50", price=None, net=net),))
    assert status(CheckName.PRICE, doc, records) is expected


@pytest.mark.parametrize(("price", "expected"), [("100.50", OK), ("100.5001", FAILED)])
def test_total_excess(price: str, expected: CheckStatus) -> None:
    records = books(orders=(order(price="100"),), receipts=(receipt("100"),))
    doc = invoice((line(quantity="60", price=price), line(quantity="40", price=price)))
    assert status(CheckName.PRICE, doc, records) is expected


@pytest.mark.parametrize(("second", "expected"), [("15.00", OK), ("15.01", FAILED)])
def test_charges(second: str, expected: CheckStatus) -> None:
    doc = invoice(adjustments=(charge("10.00"), charge(second)))
    assert status(CheckName.PRICE, doc) is expected


@pytest.mark.parametrize(
    ("unit", "quantity", "expected"),
    [
        (Unit.KILOGRAM, "101", OK),
        (Unit.KILOGRAM, "101.001", FAILED),
        (Unit.PIECE, "100", OK),
        (Unit.PIECE, "100.001", FAILED),
    ],
)
def test_accepted_quantity(unit: Unit, quantity: str, expected: CheckStatus) -> None:
    records = books(orders=(order(unit=unit),), receipts=(receipt("100"),))
    assert status(CheckName.QUANTITY, invoice((line(quantity=quantity),)), records) is expected


@pytest.mark.parametrize(("billed", "expected"), [("90", OK), ("91", FAILED)])
def test_accepted_quantity_with_earlier_invoices(billed: str, expected: CheckStatus) -> None:
    records = books(invoices=(earlier(quantity=billed),))
    assert status(CheckName.QUANTITY, records=records) is expected


def shifted(doc: InvoiceDoc, field: str, by: str) -> InvoiceDoc:
    """The same invoice with one amount of one equation moved."""
    if field == "line_net":
        first = doc.lines[0]
        assert first.net.value is not None
        moved = first.model_copy(update={"net": num(first.net.value + Decimal(by))})
        return doc.model_copy(update={"lines": (moved, *doc.lines[1:])})
    if field in ("base", "tax"):
        row = doc.vat_table[0]
        value = row.base.value if field == "base" else row.tax.value
        assert value is not None
        changed = VatRow.model_validate({**dict(row), field: num(value + Decimal(by))})
        return doc.model_copy(update={"vat_table": (changed, *doc.vat_table[1:])})
    total = {"total_net": doc.total_net, "total_vat": doc.total_vat, "gross": doc.total_gross}
    value = total[field].value
    assert value is not None
    name = "total_gross" if field == "gross" else field
    return doc.model_copy(update={name: num(value + Decimal(by))})


def consistent_gross(doc: InvoiceDoc) -> InvoiceDoc:
    net, vat = doc.total_net.value, doc.total_vat.value
    assert net is not None
    assert vat is not None
    return doc.model_copy(update={"total_gross": num(net + vat)})


@pytest.mark.parametrize("sign", ["", "-"])
@pytest.mark.parametrize("field", ["line_net", "total_net", "base", "tax", "total_vat", "gross"])
def test_equations_within_a_cent(field: str, sign: str) -> None:
    # 100 x 2.52 keeps a cent on the base from moving the rounded tax
    doc = invoice((line(quantity="100"),))

    def moved(by: str) -> CheckStatus:
        changed = shifted(doc, field, sign + by)
        # the other equations must keep holding while one is moved
        if field == "line_net":
            changed = consistent_gross(shifted(changed, "total_net", sign + by))
            changed = shifted(changed, "base", sign + by)
        if field in ("total_net", "total_vat"):
            changed = consistent_gross(changed)
        return status(CheckName.TAX, reading=InvoiceReading(page=changed))

    assert moved("0.01") is OK
    assert moved("0.011") is FAILED


@pytest.mark.parametrize(("off", "expected"), [("0.02", OK), ("0.021", FAILED)])
def test_total_vat_has_a_cent_for_each_rate(off: str, expected: CheckStatus) -> None:
    records = books(
        catalogue=(entry(), entry(article="B-1", rate="10")),
    )
    doc = invoice((line(), line(article="B-1", rate="10")))
    doc = consistent_gross(shifted(doc, "total_vat", off))
    assert status(CheckName.TAX, doc, records) is expected


def test_an_empty_rate_does_not_widen_the_tolerance() -> None:
    doc = invoice()
    empty = VatRow(rate=num("7"), base=num("0"), tax=num("0"))
    doc = doc.model_copy(update={"vat_table": (*doc.vat_table, empty)})
    assert status(CheckName.TAX, doc) is OK
    doc = consistent_gross(shifted(doc, "total_vat", "0.02"))
    assert status(CheckName.TAX, doc) is FAILED


@pytest.mark.parametrize(
    ("page_total", "expected"), [("30.244", OK), ("30.235", OK), ("30.25", FAILED)]
)
def test_hybrid_amounts_to_the_cent(page_total: str, expected: CheckStatus) -> None:
    page = invoice().model_copy(update={"total_gross": num(page_total)})
    reading = InvoiceReading(page=page, xml=invoice())
    assert status(CheckName.XML_MATCHES_PAGE, reading=reading) is expected


def test_two_orders_do_not_lend_each_other_their_price() -> None:
    def two_prices(cheap_accepted: str, *lines: tuple[str, str]) -> CheckStatus:
        records = books(
            orders=(order(price="1.00"), order("PO-2", price="100.00")),
            receipts=(receipt(cheap_accepted), receipt("1", number="PO-2")),
        )
        billed = tuple(line(quantity=quantity, price=price) for quantity, price in lines)
        doc = invoice(billed, orders=("PO-2026-001", "PO-2"))
        return status(CheckName.PRICE, doc, records)

    assert two_prices("100", ("101", "100.00")) is FAILED
    assert two_prices("100", ("100", "1.00"), ("1", "100.00")) is OK
    # the article cost 200.00 as agreed, so 204.00 is the most
    assert two_prices("100", ("100", "1.04"), ("1", "100.00")) is OK
    assert two_prices("100", ("100", "1.0401"), ("1", "100.00")) is FAILED
    # the article cost 5,100.00, so 2% allows 102.00 and the 50.00 binds first
    assert two_prices("5000", ("5000", "1.01"), ("1", "100.00")) is OK
    assert two_prices("5000", ("4999", "1.01"), ("1", "1.02"), ("1", "100.00")) is FAILED


def test_the_50_euro_is_shared_by_all_articles() -> None:
    records = books(
        orders=(
            order(price="1.00"),
            order("PO-2", price="100.00"),
            order("PO-3", price="100.00", article="B-1", description="Other"),
        ),
        receipts=(
            receipt("5000"),
            receipt("1", number="PO-2"),
            receipt("100", number="PO-3", article="B-1"),
        ),
    )

    def both(price_of_b: str) -> CheckStatus:
        lines = (
            line(quantity="5000", price="1.008"),
            line(quantity="1", price="100.00"),
            line(article="B-1", description="Other", quantity="10", price=price_of_b),
        )
        doc = invoice(lines, orders=("PO-2026-001", "PO-2", "PO-3"))
        return status(CheckName.PRICE, doc, records)

    # 40.00 above on the first article, then 10.00 or 10.01 on the second
    assert both("101.00") is OK
    assert both("101.001") is FAILED


def test_price_reason_names_the_article_the_cost_and_the_limit() -> None:
    records = books(
        orders=(order(price="1.00"), order("PO-2", price="100.00")),
        receipts=(receipt("100"), receipt("1", number="PO-2")),
    )
    doc = invoice((line(quantity="101", price="100.00"),), orders=("PO-2026-001", "PO-2"))
    assert results(doc, records)[CheckName.PRICE].reason == (
        "A-77310: billed 10100.00 EUR, the billed orders agreed 200.00 EUR for it, "
        "limit 204.00 EUR; Amounts above what the billed orders agreed add up to 9900.00 EUR, "
        "limit 50.00 EUR"
    )
