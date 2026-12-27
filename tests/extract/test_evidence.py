from extract_samples import invoice_pdf

from bap.contracts import EvidenceSource
from bap.extract import printed
from bap.extract.build import build
from bap.extract.evidence import Words
from bap.read.page import Page, Word, page_words


def empty_party() -> printed.Party:
    return printed.Party(n="", siren="", siret="", vat="")


def values(**changed: object) -> printed.Printed:
    blank: dict[str, object] = dict.fromkeys(("no", "date", "cur", "net", "tax", "gross"), "")
    for name in ("po", "l", "adj", "vt", "iban"):
        blank[name] = []
    blank |= {"s": empty_party(), "b": empty_party()}
    return printed.Printed.model_validate(blank | changed)


def test_value_without_evidence_is_rejected() -> None:
    pages = page_words(invoice_pdf())
    built = build(values(no="FA-0042", net="30,00 €", gross="31,66 €", po=["BC-0000"]), pages)
    assert built.doc.number.value == "FA-0042"
    assert built.doc.number.evidence[0].text == "FA-0042"
    assert built.doc.total_net.value is not None
    assert built.doc.total_gross.value is None
    assert built.doc.order_references == ()
    assert built.rejected == 2


def test_a_part_of_a_number_is_not_found() -> None:
    words = Words(page_words(invoice_pdf()))
    assert words.find("5,5 %")
    assert not words.find("0,00")
    assert not words.find("2,4")


def test_a_scan_allows_a_near_match_and_a_text_layer_does_not() -> None:
    line = (Word("Quineitier", 10, 10, 60, 20),)
    for source, found in ((EvidenceSource.PAGE_IMAGE, True), (EvidenceSource.PDF_TEXT, False)):
        page = Page(595, 842, source, (line,))
        assert bool(Words([page]).find("Quineltier")) is found
