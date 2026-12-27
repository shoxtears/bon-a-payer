from datetime import date
from decimal import Decimal

import pytest

from bap.extract import convert


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("1 234,56 €", "1234.56"),
        ("1\u202f234,56", "1234.56"),
        ("1.234,56 EUR", "1234.56"),
        ("1,234.56", "1234.56"),
        ("12,5", "12.5"),
        ("48,770", "48.770"),
        ("29.7608 €", "29.7608"),
        ("5,5 %", "5.5"),
        ("1.234.567", "1234567"),
        ("- 54,45 €", "-54.45"),
        ("54,45-", "-54.45"),
        ("douze", None),
        ("", None),
    ],
)
def test_numbers(text: str, value: str | None) -> None:
    assert convert.number(text) == (None if value is None else Decimal(value))


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("27 août 2026", date(2026, 8, 27)),
        ("1er mars 2026", date(2026, 3, 1)),
        ("22/08/2026", date(2026, 8, 22)),
        ("07.06.26", date(2026, 6, 7)),
        ("2026-07-09", date(2026, 7, 9)),
        ("3 févr. 2026", date(2026, 2, 3)),
        ("March 3, 2026", date(2026, 3, 3)),
        ("31/02/2026", None),
        ("août 2026", None),
    ],
)
def test_dates(text: str, value: date | None) -> None:
    assert convert.day(text) == value


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("pce", "H87"),
        ("U", "H87"),
        ("pcs.", "H87"),
        ("pièce", "H87"),
        ("kg", "KGM"),
        ("L", "LTR"),
        ("m", "MTR"),
        ("ml", "MTR"),
        ("carton", None),
    ],
)
def test_units(text: str, code: str | None) -> None:
    assert convert.unit(text) == code


@pytest.mark.parametrize(
    ("text", "code"), [("€", "EUR"), ("euros", "EUR"), ("CHF", "CHF"), ("francs", None)]
)
def test_currencies(text: str, code: str | None) -> None:
    assert convert.currency(text) == code


def test_a_number_of_more_than_40_digits_is_no_number() -> None:
    assert convert.number("9" * 41) is None
    assert convert.number("9" * 1_000_010) is None
    assert convert.number("-" + "9" * 31) == Decimal("-" + "9" * 31)
