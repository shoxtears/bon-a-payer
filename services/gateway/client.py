"""What a caller of the gateway needs beyond the Anthropic SDK."""

from collections.abc import Generator
from contextlib import contextmanager

import anthropic


class BudgetExceeded(Exception):
    """The gateway refused a call that could cross the project budget. Nothing was sent."""


@contextmanager
def budget_errors() -> Generator[None]:
    """Turn the gateway's 402 into ``BudgetExceeded`` around Anthropic SDK calls."""
    try:
        yield
    except anthropic.APIStatusError as error:
        if error.status_code == 402 and str(error.type) == "budget_exceeded":
            raise BudgetExceeded(error.message) from error
        raise
