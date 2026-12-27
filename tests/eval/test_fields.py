from decimal import Decimal

from bap.contracts import Evidence, Field, InvoiceDoc, InvoiceLine, Number
from bap.eval.fields import Outcome, score, tally

EVIDENCE = (Evidence.model_validate({"source": "pdf_text", "text": "x", "page": 1}),)


def text(value: str) -> Field[str]:
    return Field[str](value=value, evidence=EVIDENCE)


def amount(value: str) -> Field[Number]:
    return Field[Number](value=Decimal(value), evidence=EVIDENCE)


def line(**changed: object) -> InvoiceLine:
    values: dict[str, object] = {
        "article": text("AB-12"),
        "description": text("Farine de seigle"),
        "quantity": amount("12.5"),
    }
    return InvoiceLine.model_validate(values | changed)


def test_each_field_gets_its_category() -> None:
    gold = InvoiceDoc(
        number=text("FA-1"), total_net=amount("30.00"), total_vat=amount("1.65"), lines=(line(),)
    )
    read = InvoiceDoc(
        number=text("FA-2"), total_net=amount("30"), total_gross=amount("31.65"), lines=(line(),)
    )
    result = score(gold, read)
    assert result.fields["number"] is Outcome.WRONG
    assert result.fields["total_net"] is Outcome.CORRECT
    assert result.fields["total_vat"] is Outcome.MISSED
    assert result.fields["total_gross"] is Outcome.INVENTED
    assert result.fields["issue_date"] is Outcome.ABSENT
    assert not result.all_relevant
    assert tally([result]).counts["lines.*.quantity"] == {Outcome.CORRECT: 1}


def test_fields_no_check_reads_do_not_count() -> None:
    gold = InvoiceDoc(lines=(line(),))
    read = InvoiceDoc(lines=(line(description=text("Autre chose")),))
    result = score(gold, read)
    assert result.fields["lines.0.description"] is Outcome.WRONG
    assert result.all_relevant


def test_a_missing_line_is_counted() -> None:
    result = score(InvoiceDoc(lines=(line(), line())), InvoiceDoc(lines=(line(),)))
    assert result.line_count_error
    assert not result.all_relevant
