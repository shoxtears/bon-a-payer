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
    assert [r.value for r in built.doc.order_references] == [None]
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


def spaced(*words: tuple[str, float]) -> Page:
    """One line of words 10 pt high, each at its left edge, five points per character."""
    line = tuple(Word(text, x, 0, x + 5 * len(text), 10) for text, x in words)
    return Page(595, 842, EvidenceSource.PDF_TEXT, (line,))


def test_the_rest_of_an_amount_printed_with_a_space_is_not_found() -> None:
    found = Words([spaced(("HT", 0), ("1", 40), ("234,56", 48), ("€", 80))])

    assert found.find("234,56") == []
    assert found.find("1 234,56")
    assert found.find("1234,56")


def test_an_amount_in_the_next_column_is_found() -> None:
    assert Words([spaced(("4", 40), ("250,00", 90))]).find("250,00")


def test_a_report_of_an_order_or_an_account_that_is_not_on_the_page_stays_unread() -> None:
    reported = values(po=["CMD-1", "CMD-9", ""], iban=["DE89370400440532013000", " "])

    built = build(reported, [spaced(("CMD-1", 0))])

    assert [r.value for r in built.doc.order_references] == ["CMD-1", None]
    assert [i.value for i in built.doc.ibans] == [None]
    assert built.rejected == 2
