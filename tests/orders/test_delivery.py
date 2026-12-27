"""Delivery date and delivery note numbers, read from the file."""

from datetime import date

from orders_worlds import pdf

from bap.orders.delivery import read_delivery


def test_note_number_and_date_from_the_page() -> None:
    content = pdf("Facture FA-77", "Bon de livraison BL011146", "Livré le 14.06.26")
    found = read_delivery(content)
    assert found.notes == ("BL011146",)
    assert found.dates == (date(2026, 6, 14),)


def test_note_number_in_the_cell_under_its_label() -> None:
    content = pdf("Réf. facture Bon de livraison Date N° client", "F/1078 BL734370 11/09/2026")
    assert read_delivery(content).notes == ("BL734370",)


def test_delivery_date_from_the_xml() -> None:
    content = b"""<?xml version="1.0"?><Invoice xmlns:cbc="urn:c" xmlns:cac="urn:a">
      <cac:Delivery><cbc:ActualDeliveryDate>2026-05-20</cbc:ActualDeliveryDate></cac:Delivery>
    </Invoice>"""
    assert read_delivery(content).dates == (date(2026, 5, 20),)


def test_an_unreadable_file_says_nothing() -> None:
    found = read_delivery(b"not an invoice")
    assert (found.dates, found.notes) == ((), ())
