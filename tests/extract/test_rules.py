from decimal import Decimal

from extract_samples import invoice_pdf

from bap.extract.rules import RulesArm


def test_rules_read_a_plain_invoice() -> None:
    doc = RulesArm().extract(invoice_pdf()).doc
    assert doc.number.value == "FA-0042"
    assert doc.buyer.name.value == "Maison Vasseur"
    assert [f.value for f in doc.order_references] == ["BC-7788"]
    assert doc.total_net.value == Decimal("30.00")
    assert doc.total_gross.value == Decimal("31.65")
    line = doc.lines[0]
    assert (line.article.value, line.description.value) == ("AB-12", "Farine de seigle")
    assert (line.quantity.value, line.unit_price.value) == (Decimal("12.5"), Decimal("2.40"))
