"""The headings of a page and what stands beside them."""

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


def read(*lines: tuple[Word, ...]) -> str | None:
    body = tuple(
        line(300 + 15 * i, ("Soupe de poisson en bocal de 780 ml", 40, 10)) for i in range(8)
    )
    page = Page(595, 842, EvidenceSource.PDF_TEXT, (*lines, *body))
    return headings((page,), NAMES).value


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
