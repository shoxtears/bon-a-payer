"""Whether each value that was read was taken from the right place. No model."""

from decimal import localcontext

from bap.contracts import FieldBinding, InvoiceDoc, Records
from bap.match.limits import EMAX, EMIN, PRECISION
from bap.read.page import Page
from bap.verify.header import header_bindings
from bap.verify.page import Sheet
from bap.verify.table import line_bindings, read_table

__all__ = ["verify"]


def verify(
    page: InvoiceDoc, words: tuple[Page, ...], xml: InvoiceDoc | None, records: Records
) -> tuple[FieldBinding, ...]:
    """One binding per value that was read, and ``not_found`` for what the page shows and the
    reading lacks."""
    # The decimal context of the checks: long printed numbers are multiplied and rounded.
    with localcontext(prec=PRECISION, Emax=EMAX, Emin=EMIN):
        sheet = Sheet(words)
        table = read_table(sheet)
        return (
            *header_bindings(sheet, table, page, xml, records),
            *line_bindings(sheet, table, page, xml),
        )
