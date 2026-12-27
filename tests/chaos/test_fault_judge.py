"""The judge must see a defect when there is one. It is fed ledgers and database rows."""

from decimal import Decimal

from pydantic import JsonValue, TypeAdapter

from chaos import report
from chaos.judge import (
    Books,
    Breach,
    Entry,
    Outcome,
    approved_breaches,
    books_of_job,
    books_of_workflow,
    breaches,
    judge,
    judge_run,
)
from chaos.runner import Measured


def entry(number: str, quantity: str = "100", total: str = "14.40") -> Entry:
    lines = (("CDE-1", "VIS-8", Decimal(quantity)),)
    return Entry(number=number, supplier="F001", total=Decimal(total), lines=lines)


ACCEPTED = {("CDE-1", "VIS-8"): Decimal("600")}
ONE = entry("FA-1")
CONFIRMED = books_of_workflow(["confirmed"], [])


def test_judge_detects_a_duplicate() -> None:
    assert judge([ONE, ONE], CONFIRMED) is Outcome.DUPLICATE
    # Whatever our own records say about it.
    assert judge([ONE, ONE], books_of_workflow(["unresolved"], [])) is Outcome.DUPLICATE
    assert judge([ONE, ONE], books_of_job("done")) is Outcome.DUPLICATE


def test_judge_detects_a_lost_invoice() -> None:
    # Our records claim a posting that the ledger does not have.
    assert judge([], CONFIRMED) is Outcome.LOST
    assert judge([], books_of_job("done")) is Outcome.LOST
    # Nothing was posted and nobody was told.
    assert judge([], books_of_workflow(["dispatched"], [])) is Outcome.LOST
    assert judge([], books_of_workflow(["ready"], [("system", "decided", {})])) is Outcome.LOST
    assert judge([], books_of_job("posting")) is Outcome.LOST
    assert judge([], Books()) is Outcome.LOST


def test_judge_calls_a_ledger_that_contradicts_our_records_inconsistent() -> None:
    held = books_of_workflow(["rejected"], [("Claire", "rejected", {})])
    assert judge([ONE], held) is Outcome.INCONSISTENT
    assert judge([ONE], books_of_job("failed")) is Outcome.INCONSISTENT
    assert judge([ONE], Books()) is Outcome.INCONSISTENT


def test_judge_accepts_the_three_allowed_ends() -> None:
    assert judge([ONE], CONFIRMED) is Outcome.POSTED_ONCE
    assert judge([ONE], books_of_job("done")) is Outcome.POSTED_ONCE
    assert judge([], books_of_workflow([], [("Claire", "rejected", {})])) is Outcome.HELD
    finished = ("system", "finished", {"state": "held"})
    assert judge([], books_of_workflow([], [finished])) is Outcome.HELD
    assert judge([], books_of_job("failed")) is Outcome.HELD
    unresolved = books_of_workflow(["unresolved"], [])
    assert judge([], unresolved) is Outcome.UNRESOLVED
    assert judge([ONE], unresolved) is Outcome.UNRESOLVED


def test_judge_does_not_take_a_finished_note_that_says_posted_for_a_posting() -> None:
    posted = ("system", "finished", {"state": "posted"})
    assert judge([], books_of_workflow([], [posted])) is Outcome.LOST


def test_judge_detects_goods_billed_more_often_than_accepted() -> None:
    assert breaches([entry("FA-1", "300"), entry("FA-2", "300")], ACCEPTED) == []
    assert breaches([entry("FA-1", "350"), entry("FA-2", "350")], ACCEPTED) == [Breach.OVER_BILLED]
    # Goods on an order line with nothing accepted.
    assert breaches([entry("FA-1", "1")], {}) == [Breach.OVER_BILLED]


def test_judge_detects_two_entries_with_one_number() -> None:
    ledger = [entry("FA-1", "100", "14.40"), entry("fa 1", "200", "28.80")]
    assert breaches(ledger, ACCEPTED) == [Breach.NUMBER_TWICE]


def asked(question: int, check: str, status: str = "failed") -> tuple[str, str, dict[str, object]]:
    checks = [{"name": check, "status": status}]
    return ("system", "asked", {"kind": "review", "question": question, "checks": checks})


def answered(question: int, action: str = "approved") -> tuple[str, str, dict[str, object]]:
    return ("Claire", action, {"kind": "review", "question": question})


def test_judge_allows_what_a_person_approved_after_seeing_it() -> None:
    quantity = asked(1, "quantity")
    assert approved_breaches([quantity, answered(1)]) == {Breach.OVER_BILLED}
    assert approved_breaches([quantity, answered(1, "rejected")]) == set()
    assert approved_breaches([asked(1, "bank_account"), answered(1)]) == set()
    assert approved_breaches([asked(1, "quantity", "missing"), answered(1)]) == set()


def test_judge_reads_only_the_question_that_was_answered() -> None:
    # The quantity failed after the answer, or in a question that was not approved.
    events = [asked(1, "bank_account"), answered(1), asked(2, "quantity")]
    assert approved_breaches(events) == set()
    assert approved_breaches([asked(1, "quantity"), asked(2, "tax"), answered(2)]) == set()
    # A later run of the workflow counts its questions from one again.
    events = [asked(1, "quantity"), asked(1, "tax"), answered(1)]
    assert approved_breaches(events) == set()
    # What a decision says is not what a person was shown.
    decision = {"checks": [{"name": "quantity", "status": "failed"}]}
    shown = {"kind": "review", "question": 1, "decision": decision}
    assert approved_breaches([asked(1, "tax"), ("Claire", "approved", shown)]) == set()


def test_judge_calls_a_posting_left_in_dispatched_stranded() -> None:
    # A second copy was held with "already being posted", by a run that no longer exists.
    held = ("system", "finished", {"state": "held"})
    stranded = books_of_workflow(["dispatched"], [held])
    assert judge([], stranded) is Outcome.LOST
    assert judge([ONE], stranded) is Outcome.INCONSISTENT


def test_a_wrong_or_foreign_entry_is_an_outcome_of_its_own() -> None:
    wrong_total = entry("FA-1", total="99.00")
    held = books_of_job("failed")
    # An entry that is nobody's invoice, and a commit that the journal does not show.
    assert judge_run([wrong_total], [([], held)], commits=1) == [Outcome.WRONG_ENTRY]
    assert judge_run([ONE, wrong_total], [([ONE], CONFIRMED)], commits=2) == [Outcome.WRONG_ENTRY]
    assert judge_run([ONE], [([ONE], CONFIRMED)], commits=2) == [Outcome.WRONG_ENTRY]
    assert judge_run([ONE], [([ONE], CONFIRMED)], commits=1) == [Outcome.POSTED_ONCE]
    # A duplicate stays one.
    ledger = [ONE, ONE, wrong_total]
    assert judge_run(ledger, [([ONE, ONE], CONFIRMED)], commits=3) == [Outcome.DUPLICATE]


def test_the_report_counts_a_wrong_entry_against_the_system() -> None:
    record: dict[str, object] = {
        "system": "workflow",
        "cell": "single/finished/redeliver_same",
        "outcome": "wrong_entry",
        "rival": None,
        "breaches": [],
        "kills": 0,
        "struck": True,
        "stuck": False,
        "settle_s": 1.0,
    }
    body = report.build([record], [], {}, 1, "code", {}, Measured())
    systems = TypeAdapter(dict[str, dict[str, JsonValue]]).validate_python(body["systems"])
    workflow = systems["workflow"]
    totals = TypeAdapter(dict[str, JsonValue]).validate_python(workflow["totals"])
    assert totals["wrong_entry"] == 1
    assert totals["duplicate_rate_upper_95"] == 1.0
    assert workflow["not_clean"] == ["single/finished/redeliver_same"]
