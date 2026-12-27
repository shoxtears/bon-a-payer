"""What a file says about the delivery it bills.

``InvoiceDoc`` carries neither the delivery date nor the delivery note number, and both point
to a goods receipt. They are read here from the XML and from the words on the pages.
"""

import re
from collections.abc import Iterator
from datetime import date, datetime

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

from bap.read.container import open_file
from bap.read.page import page_words
from bap.read.xml import UnreadableInvoice

from .model import Delivery

NOTE_LABEL = re.compile(r"bon\s+de\s+livraison", re.IGNORECASE)
NOTE = re.compile(r"\bBL[ -]?\d{3,}\b")
DELIVERED_ON = re.compile(r"livr[ée]e?\s+le\s*:?\s*(\d{1,2}[./]\d{1,2}[./]\d{2,4})", re.IGNORECASE)
DATE_ELEMENTS = ("ActualDeliveryDate", "ActualDeliverySupplyChainEvent")


def read_delivery(content: bytes) -> Delivery:
    """Empty when the file says nothing or cannot be read."""
    try:
        opened = open_file(content)
    except UnreadableInvoice:
        return Delivery()
    text = ""
    if opened.media_type == "application/pdf":
        pages = page_words(content)
        text = "\n".join(" ".join(w.text for w in line) for p in pages for line in p.lines)
    dates = [*_xml_dates(opened.xml), *_page_dates(text)]
    notes = NOTE.findall(text) if NOTE_LABEL.search(text) else []
    return Delivery(dates=tuple(dict.fromkeys(dates)), notes=tuple(dict.fromkeys(notes)))


def _xml_dates(xml: bytes | None) -> Iterator[date]:
    if xml is None:
        return
    try:
        root = fromstring(xml)
    except (ParseError, DefusedXmlException):
        return
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] not in DATE_ELEMENTS:
            continue
        for child in element.iter():
            found = _date((child.text or "").strip(), "%Y-%m-%d", "%Y%m%d")
            if found:
                yield found


def _page_dates(text: str) -> Iterator[date]:
    for stated in DELIVERED_ON.findall(text):
        if found := _date(stated.replace("/", "."), "%d.%m.%Y", "%d.%m.%y"):
            yield found


def _date(text: str, *formats: str) -> date | None:
    for form in formats:
        try:
            return datetime.strptime(text, form).date()  # noqa: DTZ007 (a calendar date)
        except ValueError:
            continue
    return None
