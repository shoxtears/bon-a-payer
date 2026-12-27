"""R9: the two halves of a hybrid invoice agree."""

from decimal import Decimal

from bap.contracts import CheckName, CheckResult, Field, InvoiceDoc, InvoiceReading, Number

from .case import stated_order_numbers
from .findings import Findings
from .limits import round_cent
from .normalise import identifier, reference
from .values import plain, read_number, read_text, shown


def _amount(field: Field[Number]) -> Decimal | None:
    number = read_number(field)
    return None if number is None else round_cent(number)


def _show(value: object) -> str:
    return plain(value) if isinstance(value, Decimal) else shown(str(value))


def _same(found: Findings, what: str, page: object, xml: object) -> None:
    """A value shown in only one half is no disagreement."""
    if page is not None and xml is not None and page != xml:
        found.fail(f"{what}: page shows {_show(page)}, XML shows {_show(xml)}")


def _same_in_both(found: Findings, path: str, what: str, page: object, xml: object) -> None:
    """A value that has to be read in both halves or in neither."""
    found.look(path)
    _same(found, what, page, xml)
    if (page is None) != (xml is None):
        found.miss(f"{what} was read in only one of page and XML")


def _same_sets(found: Findings, what: str, page: list[str | None], xml: list[str | None]) -> None:
    ours, theirs = {v for v in page if v is not None}, {v for v in xml if v is not None}
    # a value that was not read can explain what only the other half shows
    page_only = bool(ours - theirs) and None not in xml
    xml_only = bool(theirs - ours) and None not in page
    if ours and theirs and (page_only or xml_only):
        found.fail(
            f"{what}: page shows {shown(', '.join(sorted(ours)))}, "
            f"XML shows {shown(', '.join(sorted(theirs)))}"
        )


def _order_numbers(doc: InvoiceDoc) -> list[str | None]:
    unread: list[str | None] = [
        None for f in doc.order_references if read_text(f, reference) is None
    ]
    return [*stated_order_numbers(doc), *unread]


def _compare_parties(found: Findings, page: InvoiceDoc, xml: InvoiceDoc) -> None:
    for role, ours, theirs in (
        ("supplier", page.supplier, xml.supplier),
        ("buyer", page.buyer, xml.buyer),
    ):
        for name, a, b in (
            ("siren", ours.siren, theirs.siren),
            ("siret", ours.siret, theirs.siret),
            ("vat_id", ours.vat_id, theirs.vat_id),
        ):
            found.look(f"{role}.{name}")
            _same(found, f"{role} {name}", read_text(a, identifier), read_text(b, identifier))


def _compare_lines(found: Findings, page: InvoiceDoc, xml: InvoiceDoc) -> None:
    found.look("lines")
    if len(page.lines) != len(xml.lines):
        found.fail(f"Page has {len(page.lines)} lines, XML has {len(xml.lines)}")
        return
    for index, (a, b) in enumerate(zip(page.lines, xml.lines, strict=True)):
        label = f"Line {index + 1}"
        found.look(*(f"lines.{index}.{n}" for n in ("article", "quantity", "unit_price", "net")))
        _same(found, f"{label} article", read_text(a.article), read_text(b.article))
        _same(found, f"{label} quantity", read_number(a.quantity), read_number(b.quantity))
        _same(found, f"{label} unit price", _amount(a.unit_price), _amount(b.unit_price))
        _same(found, f"{label} net amount", _amount(a.net), _amount(b.net))


def _compare(found: Findings, page: InvoiceDoc, xml: InvoiceDoc) -> None:
    number = read_text(page.number, reference), read_text(xml.number, reference)
    _same_in_both(found, "number", "Invoice number", *number)
    _same_in_both(found, "issue_date", "Issue date", page.issue_date.value, xml.issue_date.value)
    gross = _amount(page.total_gross), _amount(xml.total_gross)
    _same_in_both(found, "total_gross", "Total including VAT", *gross)
    found.look("currency", "total_net", "total_vat", "order_references", "ibans")
    _same(found, "Currency", read_text(page.currency), read_text(xml.currency))
    _same(found, "Total before VAT", _amount(page.total_net), _amount(xml.total_net))
    _same(found, "Total VAT", _amount(page.total_vat), _amount(xml.total_vat))
    _same_sets(found, "Order numbers", _order_numbers(page), _order_numbers(xml))
    accounts = ([read_text(f, identifier) for f in doc.ibans] for doc in (page, xml))
    _same_sets(found, "Bank accounts", *accounts)
    _compare_parties(found, page, xml)
    _compare_lines(found, page, xml)


def check_xml_matches_page(reading: InvoiceReading) -> CheckResult:
    found = Findings(CheckName.XML_MATCHES_PAGE)
    if reading.page is None or reading.xml is None:
        return found.not_applicable("The file has only one of a page and XML")
    _compare(found, reading.page, reading.xml)
    return found.result("Every value shown on both the page and in the XML is the same")
