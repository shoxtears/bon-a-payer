"""How a page writes numbers, dates and account numbers."""

from datetime import date
from decimal import Decimal
from enum import Enum

NBSP = "\u00a0"


class Numbers(Enum):
    """Thousands separator and decimal mark."""

    SPACE = (NBSP, ",")
    DOT = (".", ",")
    PLAIN = ("", ",")
    ENGLISH = (",", ".")


class Dates(Enum):
    SLASH = "slash"
    LONG = "long"
    SHORT = "short"
    ISO = "iso"
    ENGLISH = "english"


MONTHS = {
    Dates.LONG: (
        "janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
        "octobre", "novembre", "décembre",
    ),
    Dates.ENGLISH: (
        "January", "February", "March", "April", "May", "June", "July", "August", "September",
        "October", "November", "December",
    ),
}  # fmt: skip


def number(value: Decimal, style: Numbers) -> str:
    """Every digit of ``value``, none added."""
    thousands, mark = style.value
    whole, _, fraction = f"{value:f}".partition(".")
    grouped = f"{int(whole):,}".replace(",", thousands)
    return f"{grouped}{mark}{fraction}" if fraction else grouped


def day(value: date, style: Dates) -> str:
    match style:
        case Dates.SLASH:
            return f"{value:%d/%m/%Y}"
        case Dates.SHORT:
            return f"{value:%d.%m.%y}"
        case Dates.ISO:
            return value.isoformat()
        case _:
            return f"{value.day} {MONTHS[style][value.month - 1]} {value.year}"


def iban(value: str) -> str:
    return " ".join(value[i : i + 4] for i in range(0, len(value), 4))
