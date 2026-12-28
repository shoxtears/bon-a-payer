"""The harness needs invoices that the real checks approve, or no fault is ever reached."""

from datetime import date

import pytest

from bap.contracts import CheckStatus, InvoiceReading
from bap.match import run_checks
from chaos import invoices


@pytest.mark.parametrize("quantity", [invoices.CONTESTED, invoices.SAME_NUMBER])
def test_the_real_checks_have_nothing_against_an_invoice_with_a_rival(quantity: int) -> None:
    recorded = invoices.recorded("FA-1", quantity, review_first=False)
    reading = InvoiceReading(xml=recorded.xml)

    checks = run_checks(reading, invoices.books(), date(2026, 12, 2), None)

    held = [c for c in checks if c.status in (CheckStatus.FAILED, CheckStatus.MISSING)]
    assert held == []
