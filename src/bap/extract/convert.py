"""From the characters on the page to values. The models return text; only this module converts."""

import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation

from bap.contracts import Field, Number
from bap.match.values import read_number
from bap.read.xml import MAX_DIGITS

UNITS = {
    "H87": "h87 c62 p pc pcs pce pces u un unite unites piece pieces ea each stk",
    "KGM": "kgm kg kgs kilo kilos kilogramme kilogrammes kilogram kilograms",
    "LTR": "ltr l lt litre litres liter liters",
    # "ml" on a French invoice is a metre of length (mètre linéaire), not a millilitre.
    "MTR": "mtr m ml metre metres meter meters",
}
_UNIT_BY_WORD = {word: code for code, words in UNITS.items() for word in words.split()}

# The start of each month name in French and English, without accents.
_MONTHS = (
    ("jan",),
    ("fev", "feb"),
    ("mar",),
    ("avr", "apr"),
    ("mai", "may"),
    ("juin", "jun"),
    ("juil", "jul"),
    ("aou", "aug"),
    ("sep",),
    ("oct",),
    ("nov",),
    ("dec",),
)
_CURRENCIES = {"€": "EUR", "euro": "EUR", "euros": "EUR", "$": "USD", "£": "GBP"}


def _plain(text: str) -> str:
    """Lower case without accents."""
    decomposed = unicodedata.normalize("NFKD", text).casefold()
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def number(text: str) -> Decimal | None:
    """An amount, quantity or rate in French or English notation.

    With both a comma and a point, the later one is the decimal mark. A single mark of one kind
    is a decimal mark, since French quantities have up to three decimals; a repeated one
    separates thousands.
    """
    kept = re.sub(r"(?i)eur|usd|gbp|[€$£%\s']", "", unicodedata.normalize("NFKC", text))
    negative = kept.startswith("-") or kept.endswith("-")
    kept = kept.strip("+-")
    if not re.fullmatch(r"\d+(?:[.,]\d+)*", kept):
        return None
    marks = re.findall(r"[.,]", kept)
    if marks:
        last = marks[-1]
        if marks.count(last) == 1:
            whole, fraction = kept.rsplit(last, 1)
            kept = f"{re.sub(r'[.,]', '', whole)}.{fraction}"
        else:
            kept = re.sub(r"[.,]", "", kept)
    # Before the Decimal is built: pydantic takes a huge one for infinity and raises.
    if sum(map(str.isdigit, kept)) > MAX_DIGITS:
        return None
    try:
        value = read_number(Field[Number](value=Decimal(kept)))
    except InvalidOperation:
        return None
    # copy_negate, since the minus sign would round a long number.
    return value.copy_negate() if negative and value is not None else value


def _month(word: str) -> int | None:
    for index, starts in enumerate(_MONTHS, start=1):
        if word.startswith(starts):
            return index
    return None


def day(text: str) -> date | None:
    """A date as printed. Numeric dates are day first, unless they start with the year."""
    words = re.findall(r"\d+|[a-z]+", _plain(text))
    words = [w for w in words if w not in ("er", "st", "nd", "rd", "th", "le", "the", "of")]
    if len(words) != 3:
        return None
    first, second, third = words
    if first.isdigit() and len(first) == 4:
        year, month_word, day_word = first, second, third
    elif first.isdigit():
        day_word, month_word, year = first, second, third
    else:
        month_word, day_word, year = first, second, third
    month = int(month_word) if month_word.isdigit() else _month(month_word)
    if month is None or not (day_word.isdigit() and year.isdigit()) or len(year) not in (2, 4):
        return None
    try:
        return date(int(year) + (2000 if len(year) == 2 else 0), month, int(day_word))
    except ValueError:
        return None


def unit(text: str) -> str | None:
    """The UN/ECE code of a printed unit."""
    return _UNIT_BY_WORD.get(_plain(text).strip(" .()"))


def currency(text: str) -> str | None:
    stripped = text.strip()
    if stripped.lower() in _CURRENCIES:
        return _CURRENCIES[stripped.lower()]
    return stripped.upper() if re.fullmatch(r"[A-Za-z]{3}", stripped) else None
