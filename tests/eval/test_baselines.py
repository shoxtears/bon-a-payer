"""The loss, the simpler rules and the comparison with them."""

import hashlib
from dataclasses import replace
from decimal import Decimal
from itertools import islice
from pathlib import Path

import pytest

from bap.contracts import (
    CheckName,
    CheckResult,
    CheckStatus,
    Field,
    FileFormat,
    History,
    InvoiceDoc,
    InvoiceReading,
    Money,
    PostingRequest,
    RegisteredLine,
)
from bap.eval import baselines, data
from bap.eval.baselines import (
    Answered,
    Baseline,
    Candidate,
    case_json,
    holm,
    logistic_risks,
    mcnemar,
    opinion_of,
    ranking,
    request,
    with_vetoes,
)
from bap.eval.judge import score
from bap.extract.arms import Answer, request_hash
from bap.foundry import CLEAN, generate
from bap.pipeline import Judgement, assess, books_of, source_of
from bap.workflow.models import Values
from tests.test_policy_agreement import as_read

RECORDINGS = Path(__file__).parents[2] / "fixtures/recordings/baselines"


def clean() -> History:
    """A clean invoice without XML whose checks all pass."""
    for seed in range(1, 200):
        history = generate(seed, CLEAN)
        if history.file_format is FileFormat.PDF:
            judged = judged_of(history)
            if all(c.status is not CheckStatus.FAILED for c in judged.checks):
                return history
    raise AssertionError("no clean PDF")


def judged_of(history: History) -> Judgement:
    reading = as_read(history)
    return assess(reading, history.records, history.received_on)


def checks(**statuses: CheckStatus) -> tuple[CheckResult, ...]:
    return tuple(
        CheckResult(name=n, status=statuses.get(n.value, CheckStatus.CONFIRMED), reason="x")
        for n in CheckName
    )


def candidate(
    *, confidence: int = 0, approve: bool = False, risk: float = 0.0, **statuses: CheckStatus
) -> Candidate:
    found = checks(**statuses)
    return Candidate(
        checks=found,
        vetoed=any(c.status is CheckStatus.FAILED for c in found),
        opinion=Answered(
            decision="approve" if approve else "hold", reason="x", confidence=confidence
        ),
        risk=risk,
    )


# --- loss ---------------------------------------------------------------------------------------


def altered(
    judged: Judgement, *, values: Values | None = None, request: PostingRequest | None = None
) -> Judgement:
    """The judgement with something else to post."""
    changed = {"values": values, "request": request}
    return replace(judged, **{key: value for key, value in changed.items() if value is not None})


def booking(judged: Judgement, *lines: RegisteredLine) -> Judgement:
    assert judged.request is not None
    return altered(judged, request=judged.request.model_copy(update={"lines": lines}))


def test_a_clean_invoice_read_exactly_has_no_loss() -> None:
    history = clean()
    scored = score(history, judged_of(history))
    assert (scored.vetoed, scored.loss) == (False, False)


@pytest.mark.parametrize(
    ("changed", "value"),
    [("number", "OTHER-1"), ("total_gross", Decimal("1.00")), ("supplier_id", "SUP-X")],
)
def test_a_value_that_differs_from_the_document_is_a_loss(changed: str, value: object) -> None:
    history = clean()
    judged = judged_of(history)
    assert judged.request is not None
    field = {"number": "invoice_number"}.get(changed, changed)
    if isinstance(value, Decimal):
        value = Money(amount=value)
    request = judged.request.model_copy(update={field: value})
    scored = score(history, altered(judged, request=request))
    assert (scored.loss, scored.loss_values, scored.loss_policy, scored.loss_orders) == (
        True,
        True,
        False,
        False,
    )


def test_a_number_that_the_policy_calls_the_same_is_no_loss() -> None:
    history = clean()
    judged = judged_of(history)
    assert judged.request is not None
    number = judged.request.invoice_number.lower()
    request = judged.request.model_copy(update={"invoice_number": number})
    assert not score(history, altered(judged, request=request)).loss


def test_other_orders_than_the_true_ones_are_a_loss() -> None:
    history = clean()
    judged = judged_of(history)
    assert judged.request is not None
    request = judged.request.model_copy(update={"order_numbers": ("CDE-WRONG",)})
    scored = score(history, altered(judged, request=request))
    assert (scored.loss, scored.loss_orders, scored.loss_values) == (True, True, False)


@pytest.mark.parametrize("delta", [Decimal(-1), Decimal(1)])
def test_a_request_that_loses_or_invents_quantity_is_a_loss(delta: Decimal) -> None:
    history = clean()
    judged = judged_of(history)
    assert judged.request is not None
    first, *rest = judged.request.lines
    damaged = first.model_copy(update={"quantity": first.quantity + delta})

    scored = score(history, booking(judged, damaged, *rest))

    assert (scored.loss, scored.loss_booking) == (True, True)
    assert (scored.loss_policy, scored.loss_orders, scored.loss_values) == (False, False, False)


def test_a_wrong_unit_price_is_a_loss() -> None:
    history = clean()
    judged = judged_of(history)
    assert judged.request is not None
    first, *rest = judged.request.lines
    doubled = first.model_copy(update={"unit_price": first.unit_price * 2})

    scored = score(history, booking(judged, doubled, *rest))

    assert (scored.loss, scored.loss_booking) == (True, True)


def test_prices_are_compared_by_value() -> None:
    history = clean()
    judged = judged_of(history)
    assert judged.request is not None
    padded = [
        row.model_copy(update={"unit_price": row.unit_price.quantize(Decimal("0.000001"))})
        for row in judged.request.lines
    ]

    assert not score(history, booking(judged, *padded)).loss


def test_a_line_booked_on_an_order_that_is_not_true_is_a_loss() -> None:
    history = clean()
    judged = judged_of(history)
    assert judged.request is not None
    first, *rest = judged.request.lines
    moved = first.model_copy(update={"order_number": "CDE-WRONG"})

    scored = score(history, booking(judged, moved, *rest))

    assert (scored.loss, scored.loss_booking) == (True, True)


def test_a_quantity_split_over_two_rows_of_one_article_is_no_loss() -> None:
    history = clean()
    judged = judged_of(history)
    assert judged.request is not None
    first, *rest = judged.request.lines
    half = first.model_copy(update={"quantity": first.quantity / 2})

    assert not score(history, booking(judged, half, half, *rest)).loss


def test_an_invoice_that_cannot_be_posted_is_vetoed() -> None:
    history = clean()
    judged = judged_of(history)
    values = judged.values.model_copy(update={"currency": None})
    assert score(history, altered(judged, values=values)).vetoed


# --- ranking and comparison ---------------------------------------------------------------------


def test_ties_are_broken_by_a_reproducible_random_order() -> None:
    items = [candidate() for _ in range(50)]
    first = ranking(Baseline.NO_FAIL, items)
    assert first == ranking(Baseline.NO_FAIL, items)
    assert first != list(range(50))
    assert first != ranking(Baseline.NO_FAIL, items, seed=1)
    assert sorted(first) == list(range(50))


def test_each_rule_orders_by_its_own_figure() -> None:
    items = [
        candidate(tax=CheckStatus.FAILED, confidence=90, risk=0.1, approve=True),
        candidate(confidence=10, risk=0.9),
        candidate(confidence=50, risk=0.5),
    ]
    assert ranking(Baseline.NO_FAIL, items)[-1] == 0
    assert ranking(Baseline.MODEL, items)[0] == 0
    assert ranking(Baseline.CONFIDENCE, items) == [0, 2, 1]
    assert ranking(Baseline.LOGISTIC, items) == [0, 2, 1]


def test_vetoed_invoices_go_last_and_keep_their_order() -> None:
    items = [candidate(tax=CheckStatus.FAILED), candidate(), candidate()]
    assert with_vetoes([0, 2, 1], items) == [2, 1, 0]


def test_mcnemar_is_the_exact_one_sided_test() -> None:
    # 5 pairs where only they lose, 1 where only we do: P[Bin(6, 1/2) >= 5] = 7/64
    ours = [False] * 5 + [True] + [True, False]
    theirs = [True] * 5 + [False] + [True, False]
    assert mcnemar(ours, theirs) == pytest.approx(7 / 64)
    assert mcnemar([False], [False]) == 1.0


def test_holm_adjusts_by_rank_and_stays_monotone() -> None:
    # sorted 0.01, 0.02, 0.03, 0.5 times 4, 3, 2, 1: 0.04, 0.06, 0.06, 0.5
    assert holm([0.03, 0.01, 0.5, 0.02]) == pytest.approx([0.06, 0.04, 0.5, 0.06])
    assert holm([0.6, 0.9]) == [1.0, 1.0]


def test_the_regression_learns_which_results_lose() -> None:
    good, bad = checks(), checks(tax=CheckStatus.MISSING)
    risks = logistic_risks([good] * 20 + [bad] * 20, [False] * 20 + [True] * 20, [good, bad])
    assert risks[0] < 0.2 < 0.8 < risks[1]


# --- the model ----------------------------------------------------------------------------------


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "error"])
def test_a_refusal_counts_as_hold_with_confidence_zero(stop: str) -> None:
    opinion = opinion_of(Answer('{"decision":"approve","reason":"x","confidence":99}', stop))
    assert (opinion.decision, opinion.confidence) == ("hold", 0)


def test_an_answer_out_of_range_counts_as_hold() -> None:
    opinion = opinion_of(Answer('{"decision":"approve","reason":"x","confidence":900}', "end_turn"))
    assert (opinion.decision, opinion.confidence) == ("hold", 0)


def test_recorded_answers_are_read() -> None:
    files = sorted(RECORDINGS.glob("*.json"))
    assert files
    for file in files:
        answer = Answered.model_validate_json(
            Answer(**__import__("json").loads(file.read_text())).text
        )
        assert answer.reason
        assert 0 <= answer.confidence <= 100


def test_the_request_asks_for_a_structured_answer_with_default_thinking() -> None:
    history = clean()
    assert history.page is not None
    params = request(
        case_json(InvoiceReading(page=history.page), history.records, history.received_on, None)
    )
    assert params["model"] == "claude-haiku-5-5"
    assert "thinking" not in params
    assert "## Part 2" in str(params["system"])
    assert "## Part 3" not in str(params["system"])


def test_no_gold_value_reaches_a_prompt() -> None:
    """The request is built from the reading and the books: what only the labels know, and what
    the reading got wrong, is not in it."""
    for position in range(60):
        seed = data.DEV_FIRST_SEED + position
        (history,) = data.histories("dev", seed, position, data.SIZES["dev"])
        if history.page is None or history.xml is not None:
            continue
        misread = history.page.model_copy(
            update={"number": Field(value="MISREAD-1"), "total_gross": Field(value=Decimal("7.77"))}
        )
        reading = InvoiceReading(page=misread)
        books = books_of(history.records, misread)
        text = str(request(case_json(reading, books, history.received_on, None)))

        given = books.model_dump_json() + misread.model_dump_json()
        for gold in (history.page.number.value, str(history.page.total_gross.value)):
            if gold and gold not in given:
                assert gold not in text, history.history_id
        for tag in history.tags:
            assert tag not in text, history.history_id
        assert "billed_orders" not in text
        assert history.history_id not in text


# --- the policy that (b) and (c) read ------------------------------------------------------------


def test_the_policy_of_the_baselines_is_the_one_that_version_1_sent() -> None:
    sent = hashlib.sha256(baselines.POLICY.read_bytes()).hexdigest()

    assert sent.startswith("a6dc5baad014")
    assert baselines.system_prompt().endswith(baselines.POLICY.read_text())


def test_a_request_of_dev_has_the_key_that_version_1_sent() -> None:
    """So a stored answer of version 1 is found again, and nothing is asked twice."""
    item = next(islice(data.dataset("dev"), 12, None))  # XML only: no page reading
    row = baselines.judge_one(12, item, None)
    books = books_of(row.history.records, source_of(row.reading))
    case = case_json(row.reading, books, row.history.received_on, row.searched.link)

    # the key that the source of version 1 (commit f370512) builds for this invoice
    assert request_hash(baselines.request(case)).startswith("aff783fc38d5")


def test_what_version_2_added_to_the_reading_is_not_sent_to_the_model() -> None:
    plain = InvoiceDoc(number=Field[str](value="R-1"))
    added = plain.model_copy(
        update={
            "document_type": Field[str](value="380"),
            "preceding_invoice": Field[str](value="R-0"),
        }
    )

    assert baselines.document(added) == baselines.document(plain)
