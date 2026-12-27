"""One case for each comparison rule under "Conventions"."""

from decimal import Decimal

import pytest
from worlds import SUPPLIER, books, earlier, invoice, line, order, receipt, results, status, text

from bap.contracts import CheckName, CheckStatus, PartyFields, Unit
from bap.match.limits import round_cent
from bap.match.normalise import company_name, description, reference

OK, FAILED = CheckStatus.CONFIRMED, CheckStatus.FAILED


def test_amounts_round_halves_away_from_zero() -> None:
    assert round_cent(Decimal("1.005")) == Decimal("1.01")
    assert round_cent(Decimal("-1.005")) == Decimal("-1.01")


def test_numbers_keep_letters_and_digits_in_upper_case() -> None:
    assert reference("fa-2026/0042") == reference(" FA 2026 0042 ") == "FA20260042"
    assert reference("FA20260042") != reference("FA202642")


@pytest.mark.parametrize(
    "written",
    [
        "ATELIERS DURAND",
        "Atéliers  Durand S.A.R.L.",
        "ateliers-durand, SAS",
        "Ateliers Durand GmbH",
        "Ateliers Durand Ltd.",
    ],
)
def test_company_names(written: str) -> None:
    assert company_name(written) == company_name(SUPPLIER.name)


def test_descriptions_keep_words_that_look_like_legal_forms() -> None:
    assert description("Boîte, carton  30x20") == description("BOITE CARTON 30X20")
    assert description("Sel SA") != description("Sel")


def test_name_without_identifier_is_compared_by_the_rule() -> None:
    doc = invoice().model_copy(
        update={"supplier": PartyFields(name=text("atéliers durand s.a.s."))}
    )
    assert status(CheckName.IDENTITY, doc) is CheckStatus.MISSING


def test_earlier_invoices_of_another_supplier_do_not_count() -> None:
    other = earlier(number="FA-2026/0042", quantity="100").model_copy(update={"supplier_id": "S2"})
    found = results(records=books(invoices=(other,)))
    assert found[CheckName.NO_DUPLICATE].status is OK
    assert found[CheckName.QUANTITY].status is OK


def test_earlier_invoices_against_other_orders_do_not_count() -> None:
    records = books(invoices=(earlier(quantity="100", order_number="PO-7"),))
    assert status(CheckName.QUANTITY, records=records) is OK


def test_article_is_identified_by_description_without_a_code() -> None:
    doc = invoice((line(article=None, description="BOITE CARTON 30X20"),))
    found = results(doc)
    for name in (CheckName.ORDER_LINK, CheckName.RECEIPT, CheckName.QUANTITY, CheckName.TAX):
        assert found[name].status is OK, name


def test_article_code_wins_over_the_description() -> None:
    doc = invoice((line(description="Something else"),))
    assert status(CheckName.ORDER_LINK, doc) is OK


def test_quantities_of_one_article_on_several_lines_are_added_up() -> None:
    doc = invoice((line(quantity="50"), line(quantity="51")))
    assert status(CheckName.QUANTITY, doc) is FAILED


@pytest.mark.parametrize(
    ("unit", "expected"),
    [(Unit.KILOGRAM, OK), (Unit.LITRE, OK), (Unit.METRE, OK), (Unit.PIECE, FAILED)],
)
def test_tolerance_by_unit(unit: Unit, expected: CheckStatus) -> None:
    records = books(orders=(order(unit=unit),), receipts=(receipt("100"),))
    assert status(CheckName.QUANTITY, invoice((line(quantity="101"),)), records) is expected
