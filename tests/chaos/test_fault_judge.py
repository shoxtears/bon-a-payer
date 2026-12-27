"""The judge must see a defect when there is one. It is fed ledgers and database rows."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

from pydantic import JsonValue, TypeAdapter

from chaos import report, runner
from chaos.judge import (
    BAD,
    Books,
    Breach,
    Delivery,
    Entry,
    Invoice,
    Outcome,
    approved_breaches,
    books_of_job,
    books_of_workflow,
    breaches,
    judge,
    judge_run,
)
from chaos.matrix import Group
from chaos.runner import Measured


def entry(number: str, quantity: str = "100", total: str = "14.40") -> Entry:
    return Entry(
        number=number,
        supplier="F001",
        issued=date(2026, 12, 1),
        currency="EUR",
        net=Decimal("12.00"),
        vat=Decimal("2.40"),
        total=Decimal(total),
        lines=(("CDE-1", "VIS-8", Decimal(quantity), Decimal("0.12")),),
    )


def invoice(number: str = "FA-1", quantity: str = "100", total: str = "14.40") -> Invoice:
    return Invoice(
        number=number,
        supplier="F001",
        issued=date(2026, 12, 1),
        currency="EUR",
        net=Decimal("12.00"),
        vat=Decimal("2.40"),
        total=Decimal(total),
        quantities={"VIS-8": Decimal(quantity)},
        prices={"VIS-8": Decimal("0.12")},
    )


def asked_ledger(attempt: int) -> tuple[str, str, dict[str, object]]:
    return ("system", "asked", {"kind": "ledger", "question": attempt, "checks": []})


def accepted_ledger(attempt: int) -> tuple[str, str, dict[str, object]]:
    return ("Claire", "ledger accepted", {"kind": "ledger", "question": attempt})


UNRESOLVED = [("unresolved", 1)]
DONE = [Delivery("COMPLETED", "posted")]


def books(
    postings: list[tuple[str, int]], events: list[tuple[str, str, dict[str, object]]]
) -> Books:
    """With one delivery that still waits for the ledger answer about an unresolved posting."""
    waiting = [
        Delivery("RUNNING", phase="unresolved", attempt=a) for s, a in postings if s == "unresolved"
    ]
    return books_of_workflow(postings, events, waiting or DONE)


ACCEPTED = {("CDE-1", "VIS-8"): Decimal("600")}
ONE = entry("FA-1")
CONFIRMED = books([("confirmed", 1)], [])


def test_judge_detects_a_duplicate() -> None:
    assert judge([ONE, ONE], CONFIRMED) is Outcome.DUPLICATE
    # Whatever our own records say about it.
    assert judge([ONE, ONE], books(UNRESOLVED, [asked_ledger(1)])) is Outcome.DUPLICATE
    assert judge([ONE, ONE], books_of_job("done")) is Outcome.DUPLICATE


def test_judge_detects_a_lost_invoice() -> None:
    # Our records claim a posting that the ledger does not have.
    assert judge([], CONFIRMED) is Outcome.LOST
    assert judge([], books_of_job("done")) is Outcome.LOST
    # Nothing was posted and nobody was told.
    assert judge([], books([("dispatched", 1)], [])) is Outcome.LOST
    assert judge([], books([("ready", 1)], [("system", "decided", {})])) is Outcome.LOST
    assert judge([], books_of_job("posting")) is Outcome.LOST
    assert judge([], Books()) is Outcome.LOST


def test_judge_calls_a_ledger_that_contradicts_our_records_inconsistent() -> None:
    held = books([("rejected", 1)], [("Claire", "rejected", {})])
    assert judge([ONE], held) is Outcome.INCONSISTENT
    assert judge([ONE], books_of_job("failed")) is Outcome.INCONSISTENT
    assert judge([ONE], Books()) is Outcome.INCONSISTENT


def test_judge_accepts_the_three_allowed_ends() -> None:
    assert judge([ONE], CONFIRMED) is Outcome.POSTED_ONCE
    assert judge([ONE], books_of_job("done")) is Outcome.POSTED_ONCE
    assert judge([], books([], [("Claire", "rejected", {})])) is Outcome.HELD
    ended_held = books_of_workflow([], [], [Delivery("COMPLETED", "held")])
    assert judge([], ended_held) is Outcome.HELD
    assert judge([], books_of_job("failed")) is Outcome.HELD
    unresolved = books(UNRESOLVED, [asked_ledger(1)])
    assert judge([], unresolved) is Outcome.UNRESOLVED
    assert judge([ONE], unresolved) is Outcome.UNRESOLVED


def test_judge_does_not_take_a_finished_note_that_says_posted_for_a_posting() -> None:
    posted = ("system", "finished", {"state": "posted"})
    assert judge([], books([], [posted])) is Outcome.LOST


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
    stranded = books([("dispatched", 1)], [held])
    assert judge([], stranded) is Outcome.LOST
    assert judge([ONE], stranded) is Outcome.INCONSISTENT


def test_judge_requires_an_open_question_for_an_unresolved_posting() -> None:
    unseen = Outcome.UNRESOLVED_UNSEEN
    assert judge([], books(UNRESOLVED, [])) is unseen
    assert judge([ONE], books(UNRESOLVED, [])) is unseen
    # A question of another attempt, of a review, or one that has been answered.
    second = [("unresolved", 2)]
    assert judge([], books(second, [asked_ledger(1)])) is unseen
    assert judge([], books(UNRESOLVED, [asked(1, "quantity")])) is unseen
    answered_ = [asked_ledger(1), accepted_ledger(1)]
    assert judge([], books(UNRESOLVED, answered_)) is unseen
    again = [*answered_, asked_ledger(2)]
    assert judge([], books(second, again)) is Outcome.UNRESOLVED


def test_judge_does_not_count_a_waiting_invoice_as_held() -> None:
    waiting = books([("void", 2)], [asked(1, "quantity")])
    assert judge([], waiting) is Outcome.LOST


def test_judge_reports_a_discrepant_posting_apart() -> None:
    found = books([("discrepant", 1)], [])
    assert judge([ONE], found) is Outcome.DISCREPANT
    assert judge([ONE, ONE], found) is Outcome.DUPLICATE
    assert judge([], found) is Outcome.LOST
    assert Outcome.DISCREPANT not in BAD
    # Its booking is known to differ: it stays discrepant.
    short = entry("FA-1", "60")
    assert judge_run([short], [(invoice(), found)], commits=1) == [Outcome.DISCREPANT]


def test_judge_compares_the_booking_with_the_invoice() -> None:
    wrong = [Outcome.WRONG_ENTRY]
    assert judge_run([ONE], [(invoice(), CONFIRMED)], commits=1) == [Outcome.POSTED_ONCE]
    for booked in (
        replace(ONE, supplier="F002"),
        replace(ONE, number="FA-2"),
        replace(ONE, net=Decimal("11.00")),
        replace(ONE, vat=Decimal("2.00")),
        replace(ONE, total=Decimal("99.00")),
        entry("FA-1", "99"),
        entry("FA-1", "101"),
        replace(ONE, lines=(*ONE.lines, ("CDE-1", "VIS-9", Decimal(1), Decimal("0.12")))),
        replace(ONE, lines=()),
    ):
        assert judge_run([booked], [(invoice(), CONFIRMED)], commits=1) == wrong, booked
    # Whatever else our records say: the ledger holds something that was not invoiced.
    unresolved = books(UNRESOLVED, [asked_ledger(1)])
    assert judge_run([entry("FA-1", "99")], [(invoice(), unresolved)], commits=1) == wrong
    # One article on two lines is one quantity.
    split = replace(
        ONE,
        lines=(
            ("CDE-1", "VIS-8", Decimal(40), Decimal("0.12")),
            ("CDE-1", "VIS-8", Decimal(60), Decimal("0.12")),
        ),
    )
    assert judge_run([split], [(invoice(), CONFIRMED)], commits=1) == [Outcome.POSTED_ONCE]


def test_judge_tells_rivals_apart() -> None:
    first, second = invoice(total="14.40"), invoice(quantity="200", total="28.80")
    booked = entry("FA-1", "200", "28.80")
    outcomes = judge_run([booked], [(first, books_of_job("failed")), (second, CONFIRMED)], 1)
    assert outcomes == [Outcome.HELD, Outcome.POSTED_ONCE]


def test_a_wrong_or_foreign_entry_is_an_outcome_of_its_own() -> None:
    held = books_of_job("failed")
    ours = (invoice(), CONFIRMED)
    foreign = entry("XX-9", total="99.00")
    # An entry that is nobody's invoice, and a commit that the journal does not show.
    assert judge_run([foreign], [(invoice(), held)], commits=1) == [Outcome.WRONG_ENTRY]
    assert judge_run([ONE, foreign], [ours], commits=2) == [Outcome.WRONG_ENTRY]
    assert judge_run([ONE], [ours], commits=2) == [Outcome.WRONG_ENTRY]
    assert judge_run([ONE], [ours], commits=1) == [Outcome.POSTED_ONCE]
    # A duplicate stays one, also when the second entry has another total.
    assert judge_run([ONE, ONE, foreign], [ours], commits=3) == [Outcome.DUPLICATE]
    other_total = replace(ONE, total=Decimal("99.00"))
    assert judge_run([ONE, other_total], [ours], commits=2) == [Outcome.DUPLICATE]


def test_the_report_counts_a_wrong_entry_against_the_system() -> None:
    record: dict[str, object] = {
        "kind": "result",
        "system": "workflow",
        "cell": "single/finished/redeliver_same",
        "rep": 0,
        "outcome": "wrong_entry",
        "rival": None,
        "breaches": [],
        "kills": 0,
        "struck": True,
        "stuck": False,
        "settle_s": 1.0,
    }
    job = runner.jobs(dict.fromkeys(Group, 1), ["single/finished/redeliver_same"], ["workflow"])[0]
    body = report.build([record], [job], {}, 1, "code", {}, Measured())
    systems = TypeAdapter(dict[str, dict[str, JsonValue]]).validate_python(body["systems"])
    workflow = systems["workflow"]
    totals = TypeAdapter(dict[str, JsonValue]).validate_python(workflow["totals"])
    assert totals["wrong_entry"] == 1
    assert totals["duplicate_rate_upper_95"] == 1.0
    assert workflow["not_clean"] == ["single/finished/redeliver_same"]
    assert workflow["bad_runs"] == [
        {"cell": "single/finished/redeliver_same", "rep": 0, "what": ["wrong_entry"]}
    ]
