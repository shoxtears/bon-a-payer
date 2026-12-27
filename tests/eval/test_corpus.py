"""The ZUGFeRD corpus (H4). No test reads the corpus itself: ``fixtures/zugferd`` and pages
made here stand in for it.
"""

import io
import json
from decimal import Decimal
from pathlib import Path

import pytest
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen.canvas import Canvas

from bap.contracts import (
    CheckStatus,
    EvidenceSource,
    Field,
    InvoiceDoc,
    InvoiceLine,
    InvoiceReading,
)
from bap.eval import arms, corpus, data, freeze, readings
from bap.eval import open as access
from bap.eval.fields import Outcome
from bap.extract.arms import Answer
from bap.pipeline import approves, assess, xml_of
from bap.read.page import Page, Word
from tests.eval.test_open import repo, unchecked

__all__ = ["repo"]

FIXTURES = Path(__file__).parents[2] / "fixtures" / "zugferd"


def test_a_field_the_xml_does_not_state_is_not_scored() -> None:
    # a unit is stated and read by no check
    line = InvoiceLine(article=Field[str](value="A-1"), unit=Field[str](value="C62"))
    xml = InvoiceDoc(
        number=Field[str](value="R-1"), currency=Field[str](value="EUR"), lines=(line,)
    )
    read = InvoiceDoc(
        number=Field[str](value="R-1"),
        total_gross=Field[Decimal](value=Decimal("12.00")),
        ibans=(Field[str](value="DE08700901001234567890"),),
    )

    compared = corpus.compare(xml, read)

    assert compared.supported == {
        "number": Outcome.CORRECT,
        "currency": Outcome.MISSED,
        "lines.0.article": Outcome.MISSED,
    }
    assert compared.not_in_xml == ("total_gross", "ibans.DE08700901001234567890")


def test_files_of_one_scenario_form_one_cluster() -> None:
    symtrax = "ZUGFeRDv2/correct/symtrax/Beispiele"
    mustang = "ZUGFeRDv1/correct/Mustangproject/MustangGnuaccountingBeispielRE"
    files = [
        (path, None)
        for path in (
            "XML-Rechnung/FX/EN16931_Einfach.pdf",
            "XML-Rechnung/FX/XRECHNUNG_Einfach.pdf",
            "ZUGFeRDv1/correct/Intarsys/ZUGFeRD_1p0_COMFORT_Einfach.pdf",
            f"{symtrax}/BASIC WL/zugferd_2p1_BASIC-WL_Einfach.pdf",
            f"{symtrax}/EN16931/zugferd_2p1_EN16931_1_Teilrechnung.pdf",
            f"{symtrax}/EN16931/zugferd_2p1_EN16931_2_Teilrechnung.pdf",
            f"{symtrax}/EN16931/zugferd_2p1_EN16931_Elektron_XRechnung.pdf",
            f"{symtrax}/EN16931/zugferd_2p1_EN16931_Elektron_embedded.pdf",
            "ZUGFeRDv2/correct/FNFE-factur-x-examples/Facture_FR_MINIMUM.pdf",
            "ZUGFeRDv2/correct/FNFE-factur-x-examples/Facture_FR_BASICWL.pdf",
            f"{mustang}-20151008_504.pdf",
            f"{mustang}-20151008_504new.pdf",
            "ZUGFeRDv2/correct/intarsys/MINIMUM/zugferd_2p0_MINIMUM.pdf",
        )
    ]
    same_content = ("471102", Decimal("529.87"))
    files += [("a/first.pdf", same_content), ("b/other.pdf", same_content)]

    clusters = corpus.clusters(files)

    assert {name: len(paths) for name, paths in clusters.items()} == {
        "einfach": 4,
        "1-teilrechnung": 1,
        "2-teilrechnung": 1,
        "elektron": 2,
        "facture-fr": 2,
        "beispielre-20151008-504": 2,
        "zugferd-2p0-minimum": 1,
        "first + other": 2,
    }


def test_folders_named_fail_are_left_out(tmp_path: Path) -> None:
    for name in ("a/one.pdf", "a/two.PDF", "a/fail/x.pdf", "fail/deep/y.pdf", "failures/z.pdf"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"%PDF-")
    (tmp_path / "a/one.xml").write_bytes(b"<x/>")

    assert corpus.listed(tmp_path) == ["a/one.pdf", "a/two.PDF", "failures/z.pdf"]


def _hybrid(page_text: str, xml: bytes) -> bytes:
    page = io.BytesIO()
    canvas = Canvas(page)
    canvas.drawString(72, 700, page_text)
    canvas.save()
    writer = PdfWriter(clone_from=PdfReader(page))
    writer.add_attachment("factur-x.xml", xml)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_the_model_never_gets_the_embedded_xml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    xml = (FIXTURES / "xrechnung-einfach.cii.xml").read_bytes()
    xml = xml.replace(b"<ram:ID>471102</ram:ID>", b"<ram:ID>XMLONLY-4711</ram:ID>")
    content = _hybrid("ON-THE-PAGE", xml)
    stated = xml_of(content)
    assert stated
    assert stated.number.value == "XMLONLY-4711"
    sent: list[MessageCreateParamsNonStreaming] = []

    def answered(
        api: object, requests: dict[str, MessageCreateParamsNonStreaming], pending: Path
    ) -> dict[str, Answer]:
        sent.extend(requests.values())
        return {key: Answer("", "error") for key in requests}

    monkeypatch.setattr(arms, "answered", answered)
    monkeypatch.setattr(arms, "missing", list)
    monkeypatch.setattr(readings, "committed_usd", lambda: Decimal(0))

    corpus.rows([("hybrid.pdf", content)], label="test", pending=tmp_path / "pending.json")

    (request,) = sent
    text = json.dumps(request)
    assert "ON-THE-PAGE" in text
    assert "XMLONLY" not in text
    assert "CrossIndustry" not in text


def test_the_corpus_stays_closed_until_it_is_opened(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(access.GATE, raising=False)
    freeze.freeze(repo)

    with pytest.raises(data.SetClosed):
        next(data.corpus_files())
    with pytest.raises(freeze.Refused, match="is closed"):
        access.require_open(data.CORPUS, root=repo)

    access.open_set(data.CORPUS, root=repo, check_data=unchecked)

    assert [o.set for o in access.openings(data.CORPUS, repo)] == ["corpus"]


def test_books_built_from_the_xml_pass_every_check() -> None:
    # no order number on the invoice, so the search has to find the invented order
    doc = xml_of((FIXTURES / "zugferd1-comfort.pdf").read_bytes())
    assert doc
    books, received_on = corpus.books(doc)

    judged = assess(InvoiceReading(xml=doc), books, received_on)

    assert {c.name: c.reason for c in judged.checks if c.status is CheckStatus.FAILED} == {}
    assert {c.name: c.reason for c in judged.checks if c.status is CheckStatus.MISSING} == {}
    assert approves(judged, 0)


def _page(*lines: str) -> Page:
    rows = tuple(
        tuple(
            Word(word, 40.0 * i, 20.0 * row, 40.0 * i + 35, 20.0 * row + 10)
            for i, word in enumerate(line.split())
        )
        for row, line in enumerate(lines)
    )
    return Page(595, 842, EvidenceSource.PDF_TEXT, rows)


def test_a_printed_value_is_found_in_german_and_french_formats() -> None:
    german = corpus.Printed(
        [_page("Datum 05.03.2013 Summe 1.234,56 EUR", "DE08 7009 0100 1234 5678 90")]
    )
    french = corpus.Printed([_page("Date 05/03/2013 Total 1 234,56 €", "le 5 mars 2013")])

    for page in (german, french):
        assert page.shows("total_gross", "1234.56")
        assert page.shows("issue_date", "2013-03-05")
        assert page.shows("currency", "EUR")
        assert not page.shows("issue_date", "2013-05-03")
    assert not german.shows("total_gross", "234.56")
    assert german.shows("ibans.DE08700901001234567890", "DE08700901001234567890")
    assert corpus.Printed([_page("5. März 2013 1,234.00")]).shows("issue_date", "2013-03-05")
    assert corpus.Printed([_page("Menge 4 Stk")]).shows("lines.0.quantity", "4.0000")
