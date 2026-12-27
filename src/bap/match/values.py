"""Turning what was read into usable values, and values into text."""

from collections.abc import Callable
from decimal import Decimal

from bap.contracts import Field, Number

from .limits import round_cent

# Larger or finer than any invoice: such a number is a misreading and counts as not read.
_MAGNITUDE = 30
_DIGITS = 40


def read_text(field: Field[str], normalise: Callable[[str], str] = str.strip) -> str | None:
    """The normalised text, or None when nothing that can be compared was read."""
    if field.value is None:
        return None
    return normalise(field.value) or None


def read_number(field: Field[Number]) -> Decimal | None:
    value = field.value
    if value is None:
        return None
    parts = value.as_tuple()
    exponent = parts.exponent
    if not isinstance(exponent, int) or len(parts.digits) > _DIGITS:
        return None
    if exponent < -_MAGNITUDE or value.adjusted() > _MAGNITUDE:
        return None
    return value


def shown(text: str) -> str:
    """Text from a document, safe to put into one sentence."""
    return " ".join(text.split())


def plain(number: Decimal) -> str:
    return f"{number:f}"


def money(amount: Decimal) -> str:
    """At least two decimals, and never fewer than the amount has."""
    exponent = amount.as_tuple().exponent
    if isinstance(exponent, int) and exponent > -2:
        amount = round_cent(amount)
    return plain(amount)


def euros(amount: Decimal) -> str:
    return f"{money(amount)} EUR"
