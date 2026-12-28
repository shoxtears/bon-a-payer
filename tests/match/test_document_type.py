"""Part 2 of the policy, row ``document_type``."""

from collections.abc import Sequence

import pytest

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    CheckName,
    CheckResult,
    CheckStatus,
    Decision,
    Evidence,
    EvidenceSource,
    Field,
    InvoiceDoc,
    InvoiceReading,
    Outcome,
)
from bap.match.kind import check_document_type
from bap.risk.decide import decide

CONFIRMED, FAILED, MISSING = CheckStatus.CONFIRMED, CheckStatus.FAILED, CheckStatus.MISSING


def page(headings: str | None, *, scanned: bool = False, **fields: object) -> InvoiceDoc:
    source = EvidenceSource.PAGE_IMAGE if scanned else EvidenceSource.PDF_TEXT
    stated = Field[str]()
    if headings is not None:
        stated = Field[str](value=headings, evidence=(Evidence(source=source, text=headings),))
    fields.setdefault("number", Field[str](value="F2026/5712"))
    return InvoiceDoc.model_validate({"document_type": stated, **fields})


def xml(code: str | None, **fields: object) -> InvoiceDoc:
    stated = Field[str](value=code)
    return InvoiceDoc.model_validate({"document_type": stated, **fields})


def status(*, of_page: InvoiceDoc | None = None, of_xml: InvoiceDoc | None = None) -> CheckStatus:
    return check_document_type(InvoiceReading(page=of_page, xml=of_xml)).status


@pytest.mark.parametrize(
    "heading",
    [
        "Facture",
        "FACTURE COMMERCIALE",
        "Facture N° F2026/5712",
        "Facture n° F 2026 5712 - Date 9 mars 2026",
        "Facture du 03/03/2026",
        "Invoice #F2026/5712",
        "VAT Invoice",
        "Facture / Invoice",
    ],
)
def test_page_of_an_ordinary_invoice_is_confirmed(heading: str) -> None:
    assert status(of_page=page(heading)) is CONFIRMED


@pytest.mark.parametrize(
    "heading",
    ["Avoir", "Facture d'acompte", "FACTURE PRO FORMA", "Credit note", "Facture\nAvoir N° 12"],
)
def test_page_that_names_another_document_fails(heading: str) -> None:
    assert status(of_page=page(heading)) is FAILED


@pytest.mark.parametrize(
    "heading",
    [
        None,
        "Relevé de compte",
        "Facture de pénalités",
        "Facture de situation n° 3",
        "Factures",
        "Facture\nd'acompte",
        "Facture\nDuplicata",
        "Facture PRO 2026",
    ],
)
def test_page_without_a_known_title_is_missing(heading: str | None) -> None:
    assert status(of_page=page(heading)) is MISSING


def test_xml_code_380_is_confirmed() -> None:
    assert status(of_xml=xml("380")) is CONFIRMED


@pytest.mark.parametrize("code", ["381", "384", "386", "325"])
def test_xml_with_another_known_code_fails(code: str) -> None:
    assert status(of_xml=xml(code)) is FAILED


@pytest.mark.parametrize("code", [None, "999", "INVOICE"])
def test_xml_without_a_known_code_is_missing(code: str | None) -> None:
    assert status(of_xml=xml(code)) is MISSING


def test_scan_with_a_damaged_title_is_confirmed_on_a_scan_only() -> None:
    assert status(of_page=page("Factvre", scanned=True)) is CONFIRMED
    assert status(of_page=page("Factvre")) is MISSING
    assert status(of_page=page("Factures", scanned=True)) is MISSING
    assert status(of_page=page("Avoit", scanned=True)) is MISSING


@pytest.mark.parametrize(
    ("code", "heading", "expected"),
    [
        ("380", "Avoir", FAILED),
        ("381", "Facture", FAILED),
        ("380", "Relevé", MISSING),
        ("380", None, MISSING),
        (None, "Facture", MISSING),
        ("380", "Facture", CONFIRMED),
    ],
)
def test_page_and_xml_both_have_to_say_that_it_is_an_invoice(
    code: str | None, heading: str | None, expected: CheckStatus
) -> None:
    assert status(of_page=page(heading), of_xml=xml(code)) is expected


def charge(label: str | None, *, xpath: str | None = None) -> Adjustment:
    evidence = (
        ()
        if xpath is None
        else (Evidence(source=EvidenceSource.XML, text=label or "", xpath=xpath),)
    )
    return Adjustment(kind=AdjustmentKind.CHARGE, label=Field[str](value=label, evidence=evidence))


@pytest.mark.parametrize(
    "label",
    ["Frais de port", "Emballage (TVA 5,5 %)", "Participation aux frais d'expédition", "Freight"],
)
def test_a_charge_for_a_service_of_delivery_is_accepted(label: str) -> None:
    assert status(of_page=page("Facture", adjustments=(charge(label),))) is CONFIRMED


@pytest.mark.parametrize(
    "label", [None, "Frais de relance", "Pénalités de retard", "Frais de dossier", "Frais", "FC"]
)
def test_any_other_charge_is_missing(label: str | None) -> None:
    assert status(of_page=page("Facture", adjustments=(charge(label),))) is MISSING
    assert status(of_xml=xml("380", adjustments=(charge(label),))) is MISSING


def test_a_reason_code_of_delivery_stands_for_a_label() -> None:
    reason = "/ubl:Invoice/cac:AllowanceCharge/cbc:AllowanceChargeReasonCode"
    assert status(of_xml=xml("380", adjustments=(charge("FC", xpath=reason),))) is CONFIRMED
    assert status(of_xml=xml("380", adjustments=(charge("FI", xpath=reason),))) is MISSING


def test_a_discount_needs_no_label_of_delivery() -> None:
    discount = Adjustment(kind=AdjustmentKind.ALLOWANCE, label=Field(value="Remise fidélité"))
    assert status(of_xml=xml("380", adjustments=(discount,))) is CONFIRMED


def results(document_type: CheckStatus | None) -> Sequence[CheckResult]:
    """``None``: the results of the software before version 2, without the check."""
    named = [n for n in CheckName if n is not CheckName.DOCUMENT_TYPE]
    found = [CheckResult(name=n, status=CONFIRMED, reason="r") for n in named]
    if document_type is not None:
        name = CheckName.DOCUMENT_TYPE
        found.insert(0, CheckResult(name=name, status=document_type, reason="r"))
    return tuple(found)


@pytest.mark.parametrize("document_type", [FAILED, MISSING, None])
def test_only_a_confirmed_document_type_can_be_approved(
    document_type: CheckStatus | None,
) -> None:
    decision = decide(results(document_type), threshold=len(CheckName), alpha=None)
    assert decision.outcome is Outcome.HOLD
    assert decide(results(CONFIRMED), threshold=0, alpha=None).outcome is Outcome.APPROVE


def test_a_decision_recorded_before_version_2_still_loads() -> None:
    old = Decision(outcome=Outcome.APPROVE, checks=tuple(results(None)), score=0, threshold=0)
    assert Decision.model_validate_json(old.model_dump_json()) == old


@pytest.mark.parametrize(
    "heading",
    [
        "Facture 30 %",
        "Facture 2/3",
        "Facture n° PRO F2026/5712",
        "Facture n° ACPT 30 %",
        "Facture n° F2026/5713",
        "Facture F2026/5712 - 30 %",
        "Facture du 03/03/2026 du 04/04/2026",
        "Facture 2 avoir 2026",
    ],
)
def test_only_the_number_and_a_date_may_follow_a_title(heading: str) -> None:
    assert status(of_page=page(heading)) is MISSING


def test_a_title_with_a_number_needs_a_number_that_was_read() -> None:
    assert status(of_page=page("Facture n° F2026/5712", number=Field[str]())) is MISSING
    assert status(of_page=page("Facture", number=Field[str]())) is CONFIRMED


@pytest.mark.parametrize("code", ["FI", "ZZZ"])
def test_a_reason_code_that_contradicts_the_text_is_missing(code: str) -> None:
    text = Evidence(
        source=EvidenceSource.XML, text="Transport", xpath="/a/cbc:AllowanceChargeReason"
    )
    stated = Evidence(
        source=EvidenceSource.XML, text=code, xpath="/a/cbc:AllowanceChargeReasonCode"
    )
    adjustment = Adjustment(
        kind=AdjustmentKind.CHARGE, label=Field(value="Transport", evidence=(text, stated))
    )
    assert status(of_xml=xml("380", adjustments=(adjustment,))) is MISSING
    delivery = stated.model_copy(update={"text": "FC"})
    adjustment = Adjustment(
        kind=AdjustmentKind.CHARGE, label=Field(value="Transport", evidence=(text, delivery))
    )
    assert status(of_xml=xml("380", adjustments=(adjustment,))) is CONFIRMED


def test_an_xml_that_refers_to_an_earlier_invoice_is_missing() -> None:
    earlier = Field[str](value="F2026/17")
    assert status(of_xml=xml("380", preceding_invoice=earlier)) is MISSING
    assert status(of_xml=xml("380", preceding_invoice=Field[str](value=""))) is MISSING


@pytest.mark.parametrize(
    ("number", "expected"),
    [("AVOIR-2026-17", MISSING), ("PROFORMA-12", MISSING), ("FACTURE-2026-17", CONFIRMED)],
)
def test_a_number_that_holds_another_word_is_not_certain(
    number: str, expected: CheckStatus
) -> None:
    assert status(of_page=page(f"Facture n° {number}", number=Field[str](value=number))) is expected


@pytest.mark.parametrize(
    ("beside", "expected"),
    [
        ("F2026/5712", CONFIRMED),
        ("n° F2026/5712 du 03/03/2026", CONFIRMED),
        ("F2026/5713", MISSING),
        ("2026-AVOIR", MISSING),
        ("ACPT 30 %", MISSING),
    ],
)
def test_only_the_invoice_number_and_a_date_may_stand_beside_the_title(
    beside: str, expected: CheckStatus
) -> None:
    assert status(of_page=page(f"Facture\n{beside}")) is expected


def test_the_invoice_number_alone_is_no_title() -> None:
    assert status(of_page=page("F2026/5712")) is MISSING
