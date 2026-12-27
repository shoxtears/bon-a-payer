"""The pure parts: the approval rule, the allocation and what identifies a posting."""

from datetime import date
from decimal import Decimal

import pytest
from erp_harness import posting, world
from erp_harness import posting as example_request
from workflow_harness import checks, invoice_doc

from bap.contracts import (
    CheckStatus,
    Field,
    GoodsReceipt,
    InvoiceLine,
    Money,
    OrderLine,
    Outcome,
    PurchaseOrder,
    ReceiptLine,
    RegisteredInvoice,
    RegisteredLine,
    Unit,
)
from bap.risk.decide import MONEY, decide
from bap.workflow.allocate import allocate
from bap.workflow.posting import (
    business_key,
    not_booked,
    payload_hash,
    reference_for,
    values_of,
    with_our_rows,
)

MISSING, FAILED = CheckStatus.MISSING, CheckStatus.FAILED


@pytest.mark.parametrize(
    ("statuses", "threshold", "outcome"),
    [
        ({}, 0, Outcome.APPROVE),
        ({"identity": MISSING}, 1, Outcome.APPROVE),
        ({"identity": MISSING}, 0, Outcome.HOLD),
        ({"price": FAILED}, 10, Outcome.HOLD),
        ({}, None, Outcome.HOLD),
        # what we owe is never left undecided
        *(({name: MISSING}, 10, Outcome.HOLD) for name in MONEY),
    ],
)
def test_decide(statuses: dict[str, CheckStatus], threshold: int | None, outcome: Outcome) -> None:
    assert decide(checks(**statuses), threshold, None).outcome is outcome


def order(number: str, day: int, article: str = "VIS-8") -> PurchaseOrder:
    line = OrderLine(
        article=article, description="Vis inox 8 mm", unit=Unit.PIECE, quantity=Decimal(1000)
    )
    return PurchaseOrder(
        number=number, supplier_id="F001", ordered_on=date(2026, 11, day), lines=(line,)
    )


def receipt(order_number: str, accepted: int) -> GoodsReceipt:
    line = ReceiptLine(article="VIS-8", accepted=Decimal(accepted))
    return GoodsReceipt(
        number=f"BR-{order_number}",
        order_number=order_number,
        received_on=date(2026, 11, 30),
        lines=(line,),
    )


def billed(order_number: str, quantity: int) -> RegisteredLine:
    return RegisteredLine(
        order_number=order_number,
        article="VIS-8",
        quantity=Decimal(quantity),
        unit_price=Decimal("0.12"),
    )


def line(quantity: int, **fields: object) -> InvoiceLine:
    return InvoiceLine.model_validate(
        {
            "article": Field(value="VIS-8"),
            "quantity": Field(value=Decimal(quantity)),
            "unit_price": Field(value=Decimal("0.12")),
        }
        | fields
    )


def booked(
    lines: list[InvoiceLine],
    orders: list[PurchaseOrder],
    receipts: list[GoodsReceipt] | None = None,
    invoices: list[RegisteredInvoice] | None = None,
) -> tuple[RegisteredLine, ...]:
    records = world().model_copy(
        update={"receipts": tuple(receipts or ()), "invoices": tuple(invoices or ())}
    )
    return allocate(lines, orders, records, "F001")


def test_allocation_fills_the_oldest_order_first_up_to_what_is_unbilled() -> None:
    earlier = RegisteredInvoice(
        number="A",
        supplier_id="F001",
        issue_date=date(2026, 11, 20),
        total_gross=Decimal(1),
        lines=(billed("CDE-B", 40),),
    )
    orders = [order("CDE-A", 20), order("CDE-B", 3)]
    receipts = [receipt("CDE-B", 100), receipt("CDE-A", 50)]

    lines = booked([line(100)], orders, receipts, [earlier])

    assert lines == (billed("CDE-B", 60), billed("CDE-A", 40))


def test_the_rest_goes_to_the_cheapest_order_and_at_equal_prices_the_oldest() -> None:
    orders = [order("CDE-1", 1), order("CDE-2", 2), order("CDE-3", 3, article="OTHER")]

    lines = booked([line(70), line(30)], orders, [receipt("CDE-1", 50)])

    assert lines == (billed("CDE-1", 100),)


def test_a_line_without_a_code_is_identified_by_its_description() -> None:
    nameless = line(5, article=Field(), description=Field(value="VIS  INOX, 8 mm"))
    priced_by_net = line(4, unit_price=Field(), net=Field(value=Decimal("0.48")))

    lines = booked([nameless, priced_by_net], [order("CDE-1", 1)])

    assert lines == (billed("CDE-1", 9),)


def test_our_own_rows_join_the_books_unless_the_erp_shows_them() -> None:
    books = world()
    [shown] = books.invoices
    in_flight = example_request("R").model_copy(update={"invoice_number": "FA-2026-777"})
    also_shown = in_flight.model_copy(
        update={
            "invoice_number": "fa 2026 090",
            "total_gross": Money(amount=shown.total_gross),
        }
    )

    merged = with_our_rows(books, [in_flight, also_shown])

    assert [i.number for i in merged.invoices] == [shown.number, "FA-2026-777"]
    assert merged.invoices[1].lines == in_flight.lines


def test_business_key_ignores_how_the_number_and_the_total_are_written() -> None:
    plain = values_of(invoice_doc("FA-2026/101"), "F001")
    spaced = values_of(invoice_doc("fa 2026 101"), "F001").model_copy(
        update={"total_gross": Decimal("14.400")}
    )

    assert business_key(plain) == business_key(spaced) == "F001|FA2026101|EUR|14.4"


def test_reference_and_hash_are_stable_and_distinct() -> None:
    assert reference_for("a") == reference_for("a") != reference_for("b")
    assert len(reference_for("a")) == 21
    assert payload_hash(posting("x")) == payload_hash(posting("x")) != payload_hash(posting("y"))


def test_a_number_without_letters_or_digits_is_missing() -> None:
    assert values_of(invoice_doc("--/--"), "F001").missing() == ["number"]


def test_a_line_is_booked_against_the_order_it_names_first() -> None:
    orders = [order("CDE-1", 1), order("CDE-2", 2)]
    receipts = [receipt("CDE-1", 100), receipt("CDE-2", 60)]
    named = line(70, order_reference=Field(value="cde 2"))
    unknown = line(10, order_reference=Field(value="CDE-9"))

    lines = booked([line(50), named, unknown], orders, receipts)

    # The named line takes its 60 before the others are placed; all else fills the oldest.
    assert lines == (billed("CDE-2", 60), billed("CDE-1", 70))


def test_not_booked_names_the_line() -> None:
    doc = invoice_doc().model_copy(
        update={
            "lines": (
                line(100),
                line(5, article=Field(value="ECROU")),
                line(7, article=Field(), description=Field(value="Rondelle"), unit_price=Field()),
                line(3).model_copy(update={"quantity": Field[Decimal]()}),
            )
        }
    )
    request = posting("x").model_copy(update={"lines": (billed("CDE-1", 90),)})

    assert not_booked(doc, request) == (
        "Line 1 (VIS-8): billed 100 at 0.12 EUR, booked 90",
        "Line 2 (ECROU): billed 5 at 0.12 EUR, booked 0",
        "Line 3 (Rondelle): no unit price was read, so it is not booked",
        "Line 4 (VIS-8): the quantity was not read, so it is not booked",
    )


def test_not_booked_counts_quantities_however_they_were_split() -> None:
    nameless = line(
        4,
        article=Field(),
        description=Field(value="Vis"),
        unit_price=Field(),
        net=Field(value=Decimal("0.48")),
    )
    spaced = line(6, article=Field(value=" VIS-8 "))
    doc = invoice_doc().model_copy(update={"lines": (spaced, nameless)})
    booked = (billed("CDE-1", 7), billed("CDE-2", 3))

    assert not_booked(doc, posting("x").model_copy(update={"lines": booked})) == ()
    extra = posting("x").model_copy(update={"lines": (*booked, billed("CDE-3", 1))})
    assert not_booked(doc, extra) == (
        "The posting books 1 of VIS-8 at 0.12 EUR that no line bills",
    )
