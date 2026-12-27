"""R5: the booked lines follow the placement that the price was judged by."""

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from hypothesis import assume, given, settings
from hypothesis import strategies as st

sys.path.append(str(Path(__file__).parents[1] / "match"))
from worlds import (
    CODE,
    RECEIVED,
    WHAT,
    books,
    invoice,
    line,
    order,
    receipt,
    status,
)

from bap.contracts import (
    CatalogueEntry,
    CheckName,
    CheckStatus,
    InvoiceDoc,
    InvoiceReading,
    PostingRequest,
    PurchaseOrder,
    Records,
    RegisteredInvoice,
    RegisteredLine,
    Unit,
)
from bap.match import run_checks
from bap.workflow.posting import build_request, not_booked, values_of

OK, FAILED, MISSING = CheckStatus.CONFIRMED, CheckStatus.FAILED, CheckStatus.MISSING
CHEAP, DEAR = "PO-2026-001", "PO-2"


def two_prices(cheap_accepted: str = "100", dear_accepted: str = "1") -> Records:
    return books(
        orders=(order(price="1.00"), order(DEAR, price="100.00")),
        receipts=(receipt(cheap_accepted), receipt(dear_accepted, number=DEAR)),
    )


def request_for(doc: InvoiceDoc, records: Records) -> PostingRequest:
    return build_request(values_of(doc, "S1"), doc, None, records)


def booked(doc: InvoiceDoc, records: Records) -> dict[tuple[str, str], Decimal]:
    totals: dict[tuple[str, str], Decimal] = {}
    for row in request_for(doc, records).lines:
        place = (row.order_number, row.article)
        totals[place] = totals.get(place, Decimal(0)) + row.quantity
    return totals


def registered(request: PostingRequest) -> RegisteredInvoice:
    return RegisteredInvoice(
        number=request.invoice_number,
        supplier_id=request.supplier_id,
        issue_date=request.issue_date,
        total_gross=request.total_gross.amount,
        lines=request.lines,
    )


def test_the_dear_order_is_spent_once() -> None:
    records = two_prices()
    first = invoice((line(quantity="1", price="100.00"),), orders=(CHEAP, DEAR))
    assert status(CheckName.PRICE, first, records) is OK
    assert booked(first, records) == {(DEAR, CODE): Decimal(1)}

    records = records.model_copy(update={"invoices": (registered(request_for(first, records)),)})
    again = first.model_copy(update={"number": first.number.model_copy(update={"value": "F-2"})})

    assert status(CheckName.PRICE, again, records) is FAILED
    assert booked(again, records) == {(CHEAP, CODE): Decimal(1)}


def test_a_line_that_names_its_order_is_placed_there() -> None:
    records = two_prices(dear_accepted="5")
    doc = invoice((line(quantity="5", price="100.00", order="po 2026 001"),), orders=(CHEAP, DEAR))
    assert booked(doc, records) == {(CHEAP, CODE): Decimal(5)}
    assert status(CheckName.PRICE, doc, records) is FAILED


def test_what_finds_no_room_on_its_named_order_fills_the_others() -> None:
    records = two_prices(cheap_accepted="3")
    doc = invoice((line(quantity="4", price="1.00", order=CHEAP),), orders=(CHEAP, DEAR))
    assert booked(doc, records) == {(CHEAP, CODE): Decimal(3), (DEAR, CODE): Decimal(1)}


def test_what_finds_no_room_anywhere_goes_to_the_lowest_price() -> None:
    records = two_prices(cheap_accepted="2")
    doc = invoice((line(quantity="10", price="1.00"),), orders=(CHEAP, DEAR))
    assert booked(doc, records) == {(DEAR, CODE): Decimal(1), (CHEAP, CODE): Decimal(9)}


def test_at_equal_prices_the_older_order_then_the_lower_number() -> None:
    older = order("PO-9").model_copy(update={"ordered_on": date(2026, 10, 1)})
    orders = (order("PO-3"), order("PO-2"), older)
    records = books(orders=orders, receipts=tuple(receipt("5", number=o.number) for o in orders))
    doc = invoice((line(quantity="7"),), orders=("PO-2", "PO-3", "PO-9"))
    assert booked(doc, records) == {("PO-9", CODE): Decimal(5), ("PO-2", CODE): Decimal(2)}


def test_the_room_of_measured_goods_has_the_one_percent() -> None:
    orders = (
        order(price="1.00", unit=Unit.KILOGRAM),
        order(DEAR, price="2.00", unit=Unit.KILOGRAM),
    )
    records = books(orders=orders, receipts=(receipt("100"), receipt("100", number=DEAR)))
    doc = invoice((line(quantity="102", price="2.00"),), orders=(CHEAP, DEAR))
    assert booked(doc, records) == {(DEAR, CODE): Decimal(101), (CHEAP, CODE): Decimal(1)}


def test_codes_with_spaces_are_booked() -> None:
    records = books(orders=(order(article=f"{CODE} "),), receipts=(receipt(article=f" {CODE}"),))
    doc = invoice((line(article=f"  {CODE}"),))
    assert status(CheckName.QUANTITY, doc, records) is OK
    assert booked(doc, records) == {(CHEAP, f"{CODE} "): Decimal(10)}
    assert not_booked(doc, request_for(doc, records)) == ()


def test_an_ambiguous_article_is_missing_and_left_out() -> None:
    records = books(orders=(order(), order(DEAR, article="B-1")))
    doc = invoice((line(article=None, description=WHAT),), orders=(CHEAP, DEAR))
    assert status(CheckName.PRICE, doc, records) is MISSING
    assert request_for(doc, records).lines == ()
    assert not_booked(doc, request_for(doc, records)) == (
        "Line 1 (Boîte carton, 30x20): billed 10 at 2.52 EUR, booked 0",
    )


NUMBERS = ("PO-2026-001", "PO-2", "PO-3")


@st.composite
def shared_articles(draw: st.DrawFn) -> tuple[InvoiceDoc, Records]:
    """Articles that are on several orders at different prices, partly billed before."""
    numbers = NUMBERS[: draw(st.integers(1, 3))]
    codes = ("A-1", "A-2")[: draw(st.integers(1, 2))]
    units = {code: draw(st.sampled_from([Unit.PIECE, Unit.LITRE])) for code in codes}
    orders: list[PurchaseOrder] = []
    receipts = []
    earlier: list[RegisteredLine] = []
    prices: dict[str, list[int]] = {code: [] for code in codes}
    for day, number in enumerate(numbers, start=1):
        lines = []
        for code in codes:
            price = draw(st.integers(100, 103))
            accepted = draw(st.integers(1, 20))
            prices[code].append(price)
            one = order(
                number,
                price=str(Decimal(price).scaleb(-2)),
                unit=units[code],
                article=code + draw(st.sampled_from(["", " "])),
                description=code,
            )
            lines.extend(one.lines)
            receipts.append(receipt(str(accepted), number=number, article=code))
            before = draw(st.integers(0, accepted))
            if before:
                earlier.append(
                    RegisteredLine(
                        order_number=number,
                        article=code,
                        quantity=Decimal(before),
                        unit_price=Decimal("1.00"),
                    )
                )
        orders.append(
            order(number).model_copy(
                update={"ordered_on": date(2026, 11, day), "lines": tuple(lines)}
            )
        )
    billed = []
    for code in codes:
        for _ in range(draw(st.integers(1, 3))):
            billed.append(
                line(
                    article=draw(st.sampled_from([code, f" {code}", None])),
                    description=code,
                    quantity=str(draw(st.integers(1, 15))),
                    price=str(Decimal(draw(st.integers(90, max(prices[code])))).scaleb(-2)),
                    order=draw(st.sampled_from([None, *numbers])),
                )
            )
    past = RegisteredInvoice(
        number="F-1",
        supplier_id="S1",
        issue_date=date(2026, 11, 20),
        total_gross=Decimal("0.01"),
        lines=tuple(earlier),
    )
    records = books(
        orders=tuple(orders),
        receipts=tuple(receipts),
        invoices=(past,),
        catalogue=tuple(entry_for(code) for code in codes),
    )
    return invoice(tuple(billed), orders=numbers), records


def entry_for(code: str) -> CatalogueEntry:
    return books().catalogue[0].model_copy(update={"article": code, "description": code})


@settings(deadline=None, max_examples=300)
@given(shared_articles())
def test_every_billed_quantity_is_booked(world: tuple[InvoiceDoc, Records]) -> None:
    doc, records = world
    checks = run_checks(InvoiceReading(page=doc), records, RECEIVED)
    assume(all(c.status not in (FAILED, MISSING) for c in checks))
    request = request_for(doc, records)

    codes = {x.article.strip() for o in records.orders for x in o.lines}
    for code in codes:
        billed = sum(
            (x.quantity.value or 0 for x in doc.lines if x.description.value == code), Decimal(0)
        )
        assert billed == sum(
            (r.quantity for r in request.lines if r.article.strip() == code), Decimal(0)
        )
    here = booked(doc, records)
    for purchase in records.orders:
        for code in codes:
            taken = sum(
                (q for (n, a), q in here.items() if n == purchase.number and a.strip() == code),
                Decimal(0),
            )
            before = sum(
                (
                    r.quantity
                    for i in records.invoices
                    for r in i.lines
                    if r.order_number == purchase.number and r.article == code
                ),
                Decimal(0),
            )
            accepted = sum(
                (
                    r.accepted
                    for g in records.receipts
                    if g.order_number == purchase.number
                    for r in g.lines
                    if r.article == code
                ),
                Decimal(0),
            )
            unit = next(x.unit for x in purchase.lines if x.article.strip() == code)
            allowed = accepted * (Decimal("1.01") if unit is Unit.LITRE else 1)
            assert taken <= max(allowed - before, Decimal(0))
    assert not_booked(doc, request) == ()
