"""The numbers of the policy."""

from decimal import MAX_EMAX, MIN_EMIN, ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")
EQUATION_TOLERANCE = Decimal("0.01")
PRICE_TOLERANCE = Decimal("0.02")
"""Share of the agreed price."""
TOTAL_EXCESS_LIMIT = Decimal("50.00")
CHARGE_LIMIT = Decimal("25.00")
MEASURE_TOLERANCE = Decimal("0.01")
"""Share of the accepted quantity, for goods that are not ordered by the piece."""
CURRENCY = "EUR"

# Enough digits to keep every product and sum of readable numbers exact.
PRECISION = 200
EMAX, EMIN = MAX_EMAX, MIN_EMIN


def round_cent(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, ROUND_HALF_UP)
