"""Fuzzy matching and set search on hand-made books."""

from collections.abc import Callable
from datetime import date

import pytest
from orders_worlds import books, invoice, order, receipt

from bap.contracts import InvoiceDoc, LinkSource, OrderStatus, Records
from bap.orders import Delivery, Proposal, fuzzy, set_search, to_link

Method = Callable[[InvoiceDoc, Records], Proposal]
METHODS = pytest.mark.parametrize("method", [fuzzy, set_search], ids=["fuzzy", "set_search"])


@METHODS
def test_one_swapped_digit_finds_the_order(method: Method) -> None:
    records = books(
        (order("CDE-4512", {"A": "10"}), order("CDE-9907", {"B": "5"})),
        (receipt("BL1", "CDE-4512", {"A": "10"}), receipt("BL2", "CDE-9907", {"B": "5"})),
    )
    found = method(invoice({"A": "10"}, "CDE-4521"), records)
    assert found.order_numbers == ("CDE-4512",)
    assert len(found.evidence) == 1


@METHODS
def test_two_orders_with_the_same_articles_are_told_apart_by_receipts(method: Method) -> None:
    records = books(
        (order("CDE-1", {"A": "50"}), order("CDE-2", {"A": "50"})),
        (receipt("BL1", "CDE-1", {"A": "10"}), receipt("BL2", "CDE-2", {"A": "40"})),
    )
    assert method(invoice({"A": "40"}), records).order_numbers == ("CDE-2",)


@METHODS
def test_two_orders_that_both_fit_are_not_guessed(method: Method) -> None:
    records = books(
        (order("CDE-1", {"A": "50"}), order("CDE-2", {"A": "50"})),
        (receipt("BL1", "CDE-1", {"A": "50"}), receipt("BL2", "CDE-2", {"A": "50"})),
    )
    assert method(invoice({"A": "50"}), records).order_numbers == ()


def test_fuzzy_lets_the_delivery_decide_and_set_search_does_not() -> None:
    records = books(
        (order("CDE-1", {"A": "50"}), order("CDE-2", {"A": "50"})),
        (
            receipt("BL100001", "CDE-1", {"A": "50"}, day=12),
            receipt("BL100002", "CDE-2", {"A": "50"}, day=20),
        ),
    )
    by_date = Delivery(dates=(date(2026, 5, 20),))
    by_note = Delivery(notes=("BL 100001",))
    assert fuzzy(invoice({"A": "50"}), records, by_date).order_numbers == ("CDE-2",)
    assert fuzzy(invoice({"A": "50"}), records, by_note).order_numbers == ("CDE-1",)
    # the supplier prints that date, and R3 holds the invoice when several sets fit
    assert set_search(invoice({"A": "50"}), records).order_numbers == ()


def test_set_search_does_not_prefer_the_smaller_of_two_sets() -> None:
    records = books(
        tuple(order(n, {"A": "10"}) for n in ("CDE-1", "CDE-2", "CDE-3")),
        (
            receipt("BL1", "CDE-1", {"A": "10"}),
            receipt("BL2", "CDE-2", {"A": "6"}),
            receipt("BL3", "CDE-3", {"A": "5"}),
        ),
    )
    # CDE-1 alone fits, and so do CDE-2 and CDE-3 together
    assert set_search(invoice({"A": "10"}), records).order_numbers == ()
    assert set_search(invoice({"A": "15"}), records).order_numbers == ()
    # with 16 pieces only CDE-1 and CDE-2 fit; adding CDE-3 leaves an order to spare
    assert set_search(invoice({"A": "16"}), records).order_numbers == ("CDE-1", "CDE-2")


@METHODS
def test_several_orders_are_found_together(method: Method) -> None:
    records = books(
        (order("CDE-1", {"A": "10"}), order("CDE-2", {"B": "20"}), order("CDE-3", {"C": "5"})),
        (
            receipt("BL1", "CDE-1", {"A": "10"}),
            receipt("BL2", "CDE-2", {"B": "20"}),
            receipt("BL3", "CDE-3", {"C": "5"}),
        ),
    )
    found = method(invoice({"A": "10", "B": "20"}, "CDE-1"), records)
    assert found.order_numbers == ("CDE-1", "CDE-2")


@METHODS
def test_nothing_fits(method: Method) -> None:
    records = books(
        (order("CDE-1", {"A": "10"}), order("CDE-2", {"B": "5"}, status=OrderStatus.CLOSED)),
        (receipt("BL1", "CDE-1", {"A": "10"}), receipt("BL2", "CDE-2", {"B": "5"})),
    )
    found = method(invoice({"B": "5"}), records)
    assert found.order_numbers == ()
    assert to_link(found) is None


def test_set_search_counts_what_is_already_billed_and_accepted() -> None:
    records = books((order("CDE-1", {"A": "50"}),), (receipt("BL1", "CDE-1", {"A": "10"}),))
    assert set_search(invoice({"A": "11"}), records).order_numbers == ()


def test_set_search_gives_up_on_too_many_open_orders() -> None:
    numbers = [f"CDE-{i}" for i in range(40)]
    records = books(
        tuple(order(n, {"A": "10"}) for n in numbers),
        tuple(receipt(f"BL{n}", n, {"A": "10"}) for n in numbers),
    )
    found = set_search(invoice({"A": "390"}), records)
    assert found.order_numbers == ()
    assert "too many" in found.evidence[0]


def test_a_proposal_becomes_an_order_link() -> None:
    records = books((order("CDE-1", {"A": "10"}),), (receipt("BL1", "CDE-1", {"A": "10"}),))
    link = to_link(set_search(invoice({"A": "10"}), records))
    assert link is not None
    assert link.order_numbers == ("CDE-1",)
    assert link.source is LinkSource.FUZZY
    assert link.reason.startswith("set_search")
