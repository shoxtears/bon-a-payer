"""The eleven checks of part 2 of docs/POLICY.md."""

from datetime import date
from decimal import localcontext

from bap.contracts import CheckName, CheckResult, InvoiceReading, OrderLink, Records

from .bank import check_bank_account
from .binding import check_binding
from .case import build_case
from .duplicate import check_no_duplicate
from .hybrid import check_xml_matches_page
from .kind import check_document_type
from .limits import EMAX, EMIN, PRECISION
from .orders import check_order_link, check_quantity, check_receipt
from .parties import check_identity
from .price import check_price
from .tax import check_tax

__all__ = ["run_checks"]


def run_checks(
    reading: InvoiceReading, records: Records, received_on: date, link: OrderLink | None = None
) -> tuple[CheckResult, ...]:
    """The eleven checks in the order of ``CheckName``."""
    with localcontext(prec=PRECISION, Emax=EMAX, Emin=EMIN):
        case = build_case(reading, records, received_on, link)
        results = (
            check_document_type(reading),
            check_order_link(case),
            check_receipt(case),
            check_price(case),
            check_quantity(case),
            check_tax(case),
            check_bank_account(case),
            check_xml_matches_page(reading),
            check_binding(reading),
            check_identity(
                case.doc.supplier,
                case.doc.buyer,
                records.suppliers,
                case.supplier,
                records.buyer,
            ),
            check_no_duplicate(case),
        )
    by_name = {result.name: result for result in results}
    return tuple(by_name[name] for name in CheckName)
