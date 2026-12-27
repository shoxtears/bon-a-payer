from decimal import Decimal

import pytest
from extract_samples import client, invoice_pdf, message, recorded

from bap.extract.arms import ModelArm

XML = b"<Invoice><Number>XML-9999</Number><Total>123456.78</Total></Invoice>"


@pytest.mark.parametrize("name", ["llm-text", "llm-vision"])
def test_xml_hidden_from_pdf_arms(name: str) -> None:
    seen: list[bytes] = []
    arm = ModelArm(name, client(recorded("small_invoice"), seen))
    arm.extract(invoice_pdf())
    arm.extract(invoice_pdf(XML))
    assert seen[0] == seen[1]
    assert b"XML-9999" not in seen[1]
    assert b"123456.78" not in seen[1]


def test_a_recorded_answer_gives_the_invoice() -> None:
    reading = ModelArm("llm-text", client(recorded("small_invoice"))).extract(invoice_pdf())
    assert reading.status == "ok"
    assert reading.rejected == 0
    assert reading.doc.number.value == "FA-0042"
    assert reading.doc.total_gross.value == Decimal("31.65")
    assert reading.doc.lines[0].quantity.value == Decimal("12.5")
    assert reading.doc.lines[0].unit.value == "KGM"
    assert reading.doc.ibans[0].value == "FR7630006000011234567890189"


@pytest.mark.parametrize(
    ("stop_reason", "text", "status"),
    [
        ("refusal", "", "refusal"),
        ("max_tokens", '{"no":"FA-0042","da', "max_tokens"),
        ("end_turn", '{"no":"FA-0042"}', "invalid"),
    ],
)
def test_a_refused_or_cut_off_answer_is_an_empty_reading(
    stop_reason: str, text: str, status: str
) -> None:
    arm = ModelArm("llm-text", client(message(text, stop_reason)))
    reading = arm.extract(invoice_pdf())
    assert reading.status == status
    assert not reading.doc.number.is_read
    assert reading.output_tokens == 200
