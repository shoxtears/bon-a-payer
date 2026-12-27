"""The verifier on hand-made pages: five points per character, so two spaces part two columns."""

import re
from datetime import date
from decimal import Decimal

import pytest

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    BindingStatus,
    Company,
    EvidenceSource,
    Field,
    InvoiceDoc,
    InvoiceLine,
    PartyFields,
    Records,
    SupplierRecord,
    VatRow,
)
from bap.read.page import Page, Word
from bap.verify import verify

OK, WRONG, MISSING, CONFLICT = (
    BindingStatus.OK,
    BindingStatus.WRONG_FIELD,
    BindingStatus.NOT_FOUND,
    BindingStatus.CONFLICT,
)

INVOICE = """\
Atelier Dupont SAS                        Facture
SIREN : 111111118                         Facture n°            F-2026-17
                                          Bon de livraison      BL654321
                                          Date                  03/05/2026
                                          Échéance              02/07/2026
                                          Commande              CMD-4411
                                          Facturé à
                                          Maison Martin
                                          SIREN : 222222226
Réf.     Désignation                  Qté  Unité     P.U. HT   TVA    Montant HT
AB-100   Torchon en lin                 4  pce        2,50 €  20 %       10,00 €
AB-200   Sel fumé                       3  kg         5,00 €  20 %       15,00 €
                                          Total HT                       25,00 €
                                          Total TVA                       5,00 €
                                          Total TTC                      30,00 €
"""

RECORDS = Records(
    buyer=Company(name="Maison Martin", siren="222222226"),
    suppliers=(
        SupplierRecord(
            supplier_id="S1", company=Company(name="Atelier Dupont SAS", siren="111111118")
        ),
    ),
    catalogue=(),
    orders=(),
)


def pages(text: str, source: EvidenceSource = EvidenceSource.PDF_TEXT) -> tuple[Page, ...]:
    lines = tuple(
        tuple(
            Word(m[0], 5.0 * m.start(), 12.0 * row, 5.0 * m.end(), 12.0 * row + 10)
            for m in re.finditer(r"\S+", line)
        )
        for row, line in enumerate(text.splitlines())
    )
    return (Page(600, 800, source, tuple(line for line in lines if line)),)


def text(value: str) -> Field[str]:
    return Field[str](value=value)


def number(value: str) -> Field[Decimal]:
    return Field[Decimal](value=Decimal(value))


def line(article: str, name: str, quantity: str, price: str, net: str) -> InvoiceLine:
    return InvoiceLine(
        article=text(article),
        description=text(name),
        quantity=number(quantity),
        unit_price=number(price),
        vat_rate=number("20"),
        net=number(net),
    )


def reading(**changes: object) -> InvoiceDoc:
    doc = InvoiceDoc(
        number=text("F-2026-17"),
        currency=text("EUR"),
        issue_date=Field[date](value=date(2026, 5, 3)),
        supplier=PartyFields(name=text("Atelier Dupont SAS"), siren=text("111111118")),
        buyer=PartyFields(name=text("Maison Martin"), siren=text("222222226")),
        order_references=(text("CMD-4411"),),
        lines=(
            line("AB-100", "Torchon en lin", "4", "2.50", "10.00"),
            line("AB-200", "Sel fumé", "3", "5.00", "15.00"),
        ),
        total_net=number("25.00"),
        total_vat=number("5.00"),
        total_gross=number("30.00"),
    )
    return doc.model_copy(update=changes)


def judge(
    doc: InvoiceDoc,
    page: str = INVOICE,
    xml: InvoiceDoc | None = None,
    source: EvidenceSource = EvidenceSource.PDF_TEXT,
) -> dict[str, BindingStatus]:
    return {b.path: b.status for b in verify(doc, pages(page, source), xml, RECORDS)}


def flags(found: dict[str, BindingStatus]) -> dict[str, BindingStatus]:
    return {path: status for path, status in found.items() if status is not OK}


def test_a_right_reading_is_ok_everywhere() -> None:
    found = judge(reading())

    assert flags(found) == {}
    assert found["number"] is OK
    assert found["lines.1.unit_price"] is OK


def test_a_value_that_is_not_on_the_page_is_not_found() -> None:
    assert judge(reading(number=text("F-2026-71")))["number"] is not OK
    assert judge(reading(total_gross=number("31.00")))["total_gross"] is not OK


def test_a_labelled_value_that_was_not_read_is_not_found() -> None:
    found = judge(reading(number=Field[str](), total_vat=Field[Decimal]()))

    assert found["number"] is MISSING
    assert found["total_vat"] is MISSING


def test_the_delivery_note_as_invoice_number_is_the_wrong_field() -> None:
    assert judge(reading(number=text("BL654321")))["number"] is WRONG


def test_the_due_date_as_issue_date_is_the_wrong_field() -> None:
    due = Field[date](value=date(2026, 7, 2))

    assert judge(reading(issue_date=due))["issue_date"] is WRONG


def test_swapped_totals_are_the_wrong_field() -> None:
    found = judge(reading(total_net=number("30.00"), total_gross=number("25.00")))

    assert found["total_net"] is WRONG
    assert found["total_gross"] is WRONG


def test_the_buyer_siren_as_supplier_siren_is_the_wrong_field() -> None:
    supplier = PartyFields(name=text("Atelier Dupont SAS"), siren=text("222222226"))

    assert judge(reading(supplier=supplier))["supplier.siren"] is WRONG


def test_the_net_amount_as_unit_price_is_the_wrong_field() -> None:
    lines = (line("AB-100", "Torchon en lin", "4", "10.00", "2.50"), reading().lines[1])

    found = judge(reading(lines=lines))

    assert found["lines.0.unit_price"] is WRONG
    assert found["lines.0.net"] is WRONG


def test_an_xml_value_against_the_page_label_is_a_conflict() -> None:
    read = reading(number=text("BL654321"))

    assert judge(read, xml=read)["number"] is CONFLICT


def test_a_row_of_the_table_that_was_not_read_is_not_found() -> None:
    found = judge(reading(lines=reading().lines[:1]))

    assert found["lines.1.net"] is MISSING


def test_printed_totals_that_do_not_add_up_stay_ok() -> None:
    page = INVOICE.replace("30,00 €", "31,00 €")

    assert flags(judge(reading(total_gross=number("31.00")), page)) == {}


def test_a_wrong_identifier_printed_on_the_page_stays_ok() -> None:
    page = INVOICE.replace("111111118", "999999998")
    supplier = PartyFields(name=text("Atelier Dupont SAS"), siren=text("999999998"))

    assert judge(reading(supplier=supplier), page)["supplier.siren"] is OK


def test_empty_input_raises_nothing() -> None:
    empty = Records(buyer=Company(name="x"), suppliers=(), catalogue=(), orders=())

    assert verify(InvoiceDoc(), (), None, empty) == ()
    assert judge(reading(), "")["number"] is MISSING


def test_the_net_column_after_a_net_price_header_is_read() -> None:
    page = INVOICE.replace("P.U. HT   TVA    Montant HT", "PU net    TVA        Net HT")

    assert flags(judge(reading(), page)) == {}


def test_a_long_amount_left_of_its_column_edge_stays_in_it() -> None:
    page = INVOICE.replace("     10,00 €", "1 133 010,00 €")
    lines = (line("AB-100", "Torchon en lin", "4", "2.50", "1133010.00"), reading().lines[1])

    assert "lines.0.description" not in flags(judge(reading(lines=lines), page))
    assert judge(reading(lines=lines), page)["lines.0.net"] is OK


def test_the_address_beside_an_order_number_is_no_second_order() -> None:
    page = INVOICE.replace("Commande              CMD-4411", "Commande   4500002197    31000 Lyon")

    assert flags(judge(reading(order_references=(text("4500002197"),)), page)) == {}


def test_an_order_number_that_wraps_under_its_line_is_read_there() -> None:
    page = INVOICE.replace(
        "AB-200   Sel fumé",
        "         Réf. AB-100 - Commande\n         CMD-4411\nAB-200   Sel fumé",
    )
    first = reading().lines[0].model_copy(update={"order_reference": text("CMD-4411")})

    assert flags(judge(reading(lines=(first, reading().lines[1])), page)) == {}


def test_a_rate_that_a_scan_reads_together_with_the_amount_is_split() -> None:
    page = INVOICE.replace("20 %       10,00 €", "20%10,00 €")

    assert flags(judge(reading(), page, source=EvidenceSource.PAGE_IMAGE)) == {}


def test_a_header_that_a_scan_reads_without_its_space_names_the_column() -> None:
    page = INVOICE.replace("Montant HT", "TotalHT")

    assert flags(judge(reading(), page, source=EvidenceSource.PAGE_IMAGE)) == {}


def test_a_row_whose_quantity_a_scan_lost_is_still_a_row() -> None:
    page = INVOICE.replace("  4  pce", "     pce")
    found = judge(reading(), page, source=EvidenceSource.PAGE_IMAGE)

    assert flags(found) == {}


def test_a_second_description_line_under_a_row_that_lost_its_first_is_read() -> None:
    first = "AB-100   Torchon en lin  "
    page = INVOICE.replace(first, "AB-100                   ").replace(
        "AB-200   Sel", "         Torchon en lin\nAB-200   Sel"
    )

    assert flags(judge(reading(), page, source=EvidenceSource.PAGE_IMAGE)) == {}


def test_a_comma_that_a_scan_lost_is_not_disputed_when_the_line_adds_up() -> None:
    page = INVOICE.replace("2,50 €", " 250 €")

    assert flags(judge(reading(), page, source=EvidenceSource.PAGE_IMAGE)) == {}
    assert judge(reading(), page)["lines.0.unit_price"] is WRONG


def test_a_party_that_was_not_read_is_not_found() -> None:
    supplier = PartyFields(siren=text("111111118"))

    assert judge(reading(supplier=supplier))["supplier.name"] is MISSING


def test_a_quantity_that_neither_the_scan_nor_the_reading_has_is_not_found() -> None:
    page = INVOICE.replace("  4  pce", "     pce")
    first = reading().lines[0].model_copy(update={"quantity": Field[Decimal]()})
    found = judge(
        reading(lines=(first, reading().lines[1])), page, source=EvidenceSource.PAGE_IMAGE
    )

    assert flags(found) == {"lines.0.quantity": MISSING}


def test_an_amount_that_was_not_read_is_named_at_the_adjustment_without_one() -> None:
    page = INVOICE.replace(
        "Total HT  ", "Frais de port (TVA 20 %)  EUR 3,59\n" + " " * 42 + "Total HT"
    )
    freight = Adjustment(kind=AdjustmentKind.CHARGE)

    found = judge(reading(adjustments=(freight,)), page)

    assert found["adjustments.0.amount"] is MISSING
    assert "adjustments.1.amount" not in found


def test_an_order_number_that_a_scan_reads_with_a_zero_is_no_second_order() -> None:
    page = INVOICE.replace("CMD-4411", "P0-2026-08093")
    read = reading(order_references=(text("PO-2026-08093"),))

    assert "order_references.1" not in judge(read, page, source=EvidenceSource.PAGE_IMAGE)
    assert judge(read, page)["order_references.1"] is MISSING


def test_a_house_number_beside_the_word_order_is_no_order_number() -> None:
    page = INVOICE.replace("CMD-4411", "129 impasse des Tanneurs")

    assert "order_references.0" not in judge(reading(order_references=()), page)


@pytest.mark.parametrize("digits", [20, 30, 40])
def test_very_long_numbers_on_the_page_are_judged(digits: int) -> None:
    long = "9" * digits
    page = INVOICE + f"TVA 20 % / {long} 5,00\n"
    huge = InvoiceLine(quantity=number(long), unit_price=number(long), net=number("5.00"))
    row = VatRow(rate=number("20"), base=number(long), tax=number("5.00"))

    found = judge(reading(lines=(huge,), vat_table=(row,)), page)

    # Above 30 digits a printed number is not read, so the row cannot confirm it.
    assert found["vat_table.0.base"] is (OK if digits <= 30 else MISSING)
