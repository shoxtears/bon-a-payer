"""The headings of a page and what stands beside them."""

import pytest

from bap.contracts import EvidenceSource
from bap.extract.title import headings
from bap.read.page import Page, Word

NAMES = ("Fournitures Vexorvin SARL", "Maison Vasseur")


def line(y: float, *texts: tuple[str, float, float]) -> tuple[Word, ...]:
    """``texts``: text, left edge, height."""
    words: list[Word] = []
    for text, x, height in texts:
        for part in text.split():
            words.append(Word(part, x, y, x + 0.5 * height * len(part), y + height))
            x += 0.5 * height * (len(part) + 1)
    return tuple(words)


def read(
    *lines: tuple[Word, ...],
    names: tuple[str, ...] = NAMES,
    source: EvidenceSource = EvidenceSource.PDF_TEXT,
    more: tuple[tuple[Word, ...], ...] | None = None,
) -> str | None:
    """``more``: the lines of a second page, which has no other text."""
    body = tuple(
        line(300 + 15 * i, ("Soupe de poisson en bocal de 780 ml", 40, 10)) for i in range(8)
    )
    pages = [Page(595, 842, source, (*lines, *body))]
    if more is not None:
        pages.append(Page(595, 842, source, more))
    return headings(pages, names).value


def test_the_title_stands_alone_between_names_and_fields() -> None:
    found = read(
        line(40, ("Facture", 40, 22), ("Fournitures Vexorvin SARL", 390, 16)),
        line(70, ("N° de facture", 40, 10), ("VF26.06724", 232, 10)),
    )
    assert found == "Facture"


def test_what_stands_under_the_title_is_reported_with_it() -> None:
    found = read(line(40, ("Facture", 40, 22)), line(66, ("d'acompte", 40, 10)))
    assert found == "Facture\nd'acompte"


def test_a_second_heading_anywhere_is_reported() -> None:
    found = read(line(40, ("Facture", 40, 22)), line(600, ("PRO FORMA", 300, 30)))
    assert found == "Facture\nPRO FORMA"


def test_a_large_title_with_its_number_is_a_heading() -> None:
    assert read(line(40, ("Facture n° 2026-17", 40, 22))) == "Facture n° 2026-17"


def test_text_of_the_usual_size_is_no_title() -> None:
    assert read(line(40, ("Facture", 40, 10))) is None


def test_a_large_label_without_a_value_is_a_heading() -> None:
    found = read(line(40, ("Facture", 40, 22)), line(600, ("Bon de livraison", 40, 22)))
    assert found == "Facture\nBon de livraison"


def test_names_that_a_scan_ran_together_are_no_headings() -> None:
    found = read(line(40, ("Facture", 40, 22), ("FournituresVexorvin SARL", 200, 22)))
    assert found == "Facture"


def test_an_address_above_a_centred_title_is_not_beside_it() -> None:
    found = read(line(101, ("31000 Toulouse", 260, 11)), line(132, ("Facture", 262, 24)))
    assert found == "Facture"


TITLE = line(40, ("Facture", 40, 22))


def test_a_page_of_large_text_only_has_headings() -> None:
    found = read(
        TITLE, more=(line(300, ("PRO FORMA", 100, 40)), line(360, ("NE PAS PAYER", 100, 40)))
    )
    assert found == "Facture\nPRO FORMA\nNE PAS PAYER"


def test_a_large_word_makes_its_segment_a_heading() -> None:
    found = read(TITLE, line(200, ("AVOIR", 40, 15), ("n° AV-2026-17 du 03/03/2026", 82, 9)))
    assert found == "Facture\nAVOIR n° AV-2026-17 du 03/03/2026"


@pytest.mark.parametrize(
    "heading", ["2EMERELANCE", "2026-AVOIR", "3-SITUATION", "Bon de livraison n° 123"]
)
def test_a_large_text_is_no_value_because_it_has_a_digit(heading: str) -> None:
    assert read(TITLE, line(200, (heading, 40, 22))) == f"Facture\n{heading}"


def test_letters_before_a_number_are_no_value_in_large_text() -> None:
    found = read(TITLE, line(66, ("ACPT 30 %", 40, 15)))
    assert found == "Facture\nACPT 30 %"


@pytest.mark.parametrize("large", ["1 234,56 EUR", "12 mars 2026", "Date 03/03/2026"])
def test_a_large_amount_or_date_is_a_value(large: str) -> None:
    assert read(TITLE, line(200, (large, 40, 22))) == "Facture"


@pytest.mark.parametrize(
    ("heading", "name"),
    [("AVOIR", "Savoir Fer SARL"), ("DEVIS", "Davis SARL"), ("Fer", "Savoir Fer SARL")],
)
def test_a_heading_that_is_like_a_word_of_a_name_stays(heading: str, name: str) -> None:
    for source in (EvidenceSource.PDF_TEXT, EvidenceSource.PAGE_IMAGE):
        found = read(TITLE, line(200, (heading, 40, 22)), names=(name,), source=source)
        assert found == f"Facture\n{heading}"


def test_a_scan_may_change_a_character_of_a_whole_name() -> None:
    misread = (
        line(200, ("Fournitures Vexorvin", 40, 22)),
        line(230, ("Fournitures Vexorwin", 40, 22)),
    )
    scanned = read(TITLE, misread[1], source=EvidenceSource.PAGE_IMAGE)
    assert scanned == "Facture"
    assert read(TITLE, misread[1]) == "Facture\nFournitures Vexorwin"
    assert read(TITLE, misread[0]) == "Facture"


def test_a_name_that_wraps_over_two_lines_is_no_heading() -> None:
    name = line(100, ("Fournitures", 40, 15)), line(117, ("Vexorvin SARL", 40, 15))
    address = line(134, ("30 allée des Frênes", 40, 10))
    assert read(TITLE, *name, address) == "Facture"
    avoir = line(100, ("AVOIR", 40, 15)), name[1]
    assert read(TITLE, *avoir) == "Facture\nAVOIR\nVexorvin SARL"


def test_an_identifier_beside_its_label_is_a_value_in_large_text_too() -> None:
    footer = line(760, ("SIREN:080687692-SIRET:08068769200097-TVA:FR73080687692", 40, 15))
    assert read(TITLE, footer) == "Facture"


@pytest.mark.parametrize("source", [EvidenceSource.PDF_TEXT, EvidenceSource.PAGE_IMAGE])
@pytest.mark.parametrize(
    ("heading", "name"),
    [
        ("DUPLICATA", "Duplicata Services SARL"),
        ("RELANCE", "Relance Industrie SARL"),
        ("AVOIR", "Savoir Fer SARL"),
        ("ACOMPTE", "Compte Pro SARL"),
    ],
)
def test_a_heading_above_a_name_that_holds_its_word_stays(
    heading: str, name: str, source: EvidenceSource
) -> None:
    stacked = line(200, (heading, 40, 22)), line(226, (name, 40, 22))
    assert read(TITLE, *stacked, names=(name,), source=source) == f"Facture\n{heading}"


@pytest.mark.parametrize(
    "heading",
    ["N° client 4711-AVOIR", "SIREN 732829320-DUPLICATA", "Code client 2026-RAPPEL"],
)
def test_a_word_joined_to_a_code_in_large_text_stays(heading: str) -> None:
    assert read(TITLE, line(200, (heading, 40, 22))) == f"Facture\n{heading}"


def test_each_page_with_enough_words_has_its_own_usual_size() -> None:
    small = tuple(line(200 + 12 * i, ("Soupe de poisson en bocal", 40, 8)) for i in range(8))
    terms = tuple(line(40 + 12 * i, ("Conditions de vente et de", 40, 10)) for i in range(30))
    first = Page(595, 842, EvidenceSource.PDF_TEXT, (TITLE, line(80, ("AVOIR", 40, 12)), *small))
    second = Page(595, 842, EvidenceSource.PDF_TEXT, terms)
    assert headings((first, second), NAMES).value == "Facture\nAVOIR"


def test_small_terms_on_another_page_make_no_heading_of_ordinary_text() -> None:
    terms = tuple(line(40 + 8 * i, ("Conditions de vente et de", 40, 6)) for i in range(60))
    assert read(TITLE, line(200, ("Livraison à quai", 40, 10)), more=terms) == "Facture"


@pytest.mark.parametrize("share", ["30 %", "2/3"])
def test_a_share_in_large_text_is_no_value(share: str) -> None:
    assert read(TITLE, line(200, (share, 300, 22))) == f"Facture\n{share}"


@pytest.mark.parametrize("beside", ["ACPT 30 %", "2026-AVOIR"])
def test_letters_beside_the_title_are_no_value_without_a_label(beside: str) -> None:
    assert read(TITLE, line(66, (beside, 40, 10))) == f"Facture\n{beside}"


@pytest.mark.parametrize(
    "beside", ["n° FAC 26 6121", "N° client C-118", "03/03/2026", "12 mars 2026"]
)
def test_a_number_or_date_beside_the_title_is_a_value(beside: str) -> None:
    assert read(TITLE, line(66, (beside, 40, 10))) == "Facture"
