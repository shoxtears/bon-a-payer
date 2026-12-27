"""A run may be thrown away or called good only for a reason that is stored with it."""

import asyncio
import contextlib
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import ClassVar

import pytest
from pydantic import JsonValue, TypeAdapter

import bap
from chaos import __main__ as entry
from chaos import report, runner
from chaos.judge import (
    BAD,
    Delivery,
    Outcome,
    books_of_workflow,
    judge,
    judge_facts,
    ledger_findings,
)
from chaos.lane import Discarded, Job, Record
from chaos.matrix import Group
from chaos.probe import GAVE_UP, arm, probe_of

INVOICE: dict[str, object] = {
    "number": "FA-1",
    "supplier": "F001",
    "issued": "2026-12-01",
    "currency": "EUR",
    "net": "12.00",
    "vat": "2.40",
    "total": "14.40",
    "quantities": {"VIS-8": "100"},
    "prices": {"VIS-8": "0.12"},
}
LINE: dict[str, object] = {
    "NO_FACT": "FA-1",
    "CODE_FRS": "F001",
    "DT_FACT": "20261201",
    "DEV": "EUR",
    "MT_HT": "12.00",
    "MT_TVA": "2.40",
    "MT_TTC": "14.40",
    "LIGNES": [{"NO_CDE": "CDE-1", "CODE_ART": "VIS-8", "QTE": "100", "PU_HT": "0.12"}],
}
DONE_POSTED = Delivery(status="COMPLETED", state="posted")
ASKED = ["system", "asked", {"kind": "ledger", "question": 1}]


def facts(
    journal: list[object] | None = None,
    states: tuple[str, ...] = ("confirmed",),
    events: list[object] | None = None,
    deliveries: list[Delivery] | None = None,
    held_explained: bool = False,
) -> dict[str, object]:
    entries = [LINE] if journal is None else journal
    return {
        "invoices": [INVOICE],
        "journal": entries,
        "commits": len(entries),
        "books": [{"postings": [[state, 1, ""] for state in states], "events": events or []}],
        "trails": [events or []],
        "deliveries": [asdict(d) for d in (deliveries or [DONE_POSTED])],
        "plan": {"cancels": False, "takeover": False, "held_explained": held_explained},
        "worker_failed": False,
    }


def outcome(found: dict[str, object]) -> Outcome:
    return judge_facts(found).outcomes[0]


def booked(**changes: object) -> list[object]:
    return [LINE | changes]


# C3: what the workflow ended as


def test_a_workflow_that_failed_is_not_a_held_or_posted_invoice() -> None:
    assert outcome(facts()) is Outcome.POSTED_ONCE
    for status in ("FAILED", "TIMED_OUT", "CANCELED", "TERMINATED", "RUNNING"):
        found = facts(deliveries=[Delivery(status=status)])
        assert outcome(found) is Outcome.WORKFLOW_FAILED, status
    assert Outcome.WORKFLOW_FAILED in BAD


def test_a_cancelled_or_taken_over_workflow_ends_as_its_cell_says() -> None:
    for status, told in (("CANCELED", "cancels"), ("TERMINATED", "takeover")):
        found = facts(deliveries=[Delivery(status=status)])
        found["plan"] = {"cancels": False, "takeover": False, "held_explained": False} | {
            told: True
        }
        assert outcome(found) is Outcome.POSTED_ONCE, status


def test_a_worker_that_stopped_by_itself_is_a_result_of_its_own() -> None:
    assert outcome(facts() | {"worker_failed": True}) is Outcome.WORKER_FAILED
    doubled = facts([LINE, LINE]) | {"worker_failed": True}
    assert outcome(doubled) is Outcome.DUPLICATE
    assert Outcome.WORKER_FAILED in BAD


def test_an_unresolved_posting_needs_a_run_that_can_still_take_the_answer() -> None:
    waiting = Delivery(status="RUNNING", phase="unresolved", attempt=1)
    asked = facts([], ("unresolved",), [ASKED], [waiting])
    assert outcome(asked) is Outcome.UNRESOLVED
    over = facts([], ("unresolved",), [ASKED], [Delivery(status="COMPLETED", state="unresolved")])
    assert outcome(over) is Outcome.UNRESOLVED_UNSEEN


def test_a_reservation_that_no_run_will_send_is_stranded() -> None:
    gone = [Delivery(status="COMPLETED", state="held")]
    rejected = [("Claire", "rejected", {})]
    for state in ("ready", "dispatched"):
        assert judge([], books_of_workflow([(state, 1)], rejected, gone)) is Outcome.LOST
    assert judge([], books_of_workflow([("void", 2)], rejected, gone)) is Outcome.HELD


def test_a_copy_held_because_another_delivery_posts_holds_nothing_by_itself() -> None:
    refusal = "already posted / being posted by other (ready)"
    refused = [("system", "posting refused", {"reason": refusal})]
    copy = Delivery(status="COMPLETED", state="held", reason=refusal)
    assert judge([], books_of_workflow([], refused, [copy])) is Outcome.LOST
    own = Delivery(status="COMPLETED", state="held", reason="shadow mode")
    assert judge([], books_of_workflow([], refused, [copy, own])) is Outcome.HELD


# C4: the whole booking


@pytest.mark.parametrize(
    "journal",
    [
        booked(LIGNES=[{"NO_CDE": "CDE-1", "CODE_ART": "VIS-8", "QTE": "100", "PU_HT": "999"}]),
        booked(DT_FACT="20200101"),
        booked(DEV="USD"),
    ],
)
def test_price_date_and_currency_are_compared(journal: list[object]) -> None:
    assert outcome(facts(journal)) is Outcome.WRONG_ENTRY


# C7: held without a cause


def test_held_needs_a_cause() -> None:
    held = Delivery(status="COMPLETED", state="held", reason="rejected by Claire")
    rejected: list[object] = [["Claire", "rejected", {}]]
    alone = facts([], ("void",), rejected, [held])
    assert outcome(alone) is Outcome.HELD_UNEXPLAINED
    assert outcome(facts([], ("void",), rejected, [held], held_explained=True)) is Outcome.HELD
    failed_dispatch: list[object] = [["system", "ready -> void", {}], *rejected]
    assert outcome(facts([], ("void",), failed_dispatch, [held])) is Outcome.HELD


# C1: what a discarded attempt shows


def test_a_double_posting_is_found_whatever_else_failed() -> None:
    assert ledger_findings(facts()) == []
    assert ledger_findings(facts([])) == []
    assert "duplicate" in ledger_findings(facts([LINE, LINE]))
    assert ledger_findings(facts(booked(MT_TTC="99.00"))) == ["wrong_entry"]


def record(job: Job, **changes: object) -> Record:
    plain = Record(
        job.system, job.cell.id, job.rep, Outcome.POSTED_ONCE, 0, True, 1, 1, None, [], 1.0,
        False, {},
    )  # fmt: skip
    return replace(plain, **changes)  # pyright: ignore[reportArgumentType]


class FakeLane:
    """Stands for a lane: each call of ``run`` takes the next thing to do."""

    script: ClassVar[list[Exception | dict[str, object]]] = []

    def __init__(self, *_: object) -> None:
        pass

    @contextlib.asynccontextmanager
    async def running(self):
        yield self

    async def reset(self) -> None:
        pass

    async def run(self, job: Job) -> Record:
        step = FakeLane.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return record(job, **step)


def fake_runner(monkeypatch: pytest.MonkeyPatch) -> list[Job]:
    async def nothing(*_: object, **__: object) -> None:
        return None

    async def yes(_: object) -> bool:
        return True

    async def mib() -> float:
        return 1.0

    monkeypatch.setattr(runner, "connect", nothing)
    monkeypatch.setattr(runner, "temporal_alive", yes)
    monkeypatch.setattr(runner, "temporal_mib", mib)
    monkeypatch.setattr(runner, "Lane", FakeLane)
    return runner.jobs(
        dict.fromkeys(Group, 1), ["single/dispatch:before_send/late_beyond"], ["workflow"]
    )


def start(todo: list[Job], results: Path, code: str) -> runner.Measured:
    left = runner.remaining(todo, results, code)
    return asyncio.run(runner.run(left, 1, results, code, "abc123"))


def totals(todo: list[Job], results: Path, code: str) -> dict[str, JsonValue]:
    body = report.build(runner.lines(results, code), todo, {}, 1, code, {}, runner.Measured())
    return TypeAdapter(dict[str, JsonValue]).validate_json(json.dumps(body))


def test_a_discarded_attempt_is_a_line_that_a_later_start_still_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    todo = fake_runner(monkeypatch)
    results = tmp_path / "runs.jsonl"
    code = runner.fingerprint()
    lost = Discarded("the ERP died", {"journal": [LINE], "books": [], "commits": 1})
    FakeLane.script[:] = [lost, {}]

    assert start(todo, results, code).errors == 1
    assert start(todo, results, code).errors == 0

    [discarded] = [x for x in runner.lines(results, code) if x["kind"] == "discarded"]
    assert discarded["journal"] == [LINE]
    assert discarded["commits"] == 1
    assert "the ERP died" in str(discarded["reason"])
    assert discarded["commit"] == "abc123"
    body = totals(todo, results, code)
    attempts = TypeAdapter(dict[str, JsonValue]).validate_python(body["discarded"])
    assert attempts["errors"] == 1
    assert attempts["attempts"] == 1
    assert attempts["interrupted"] == 0


# C2: one code


def test_the_fingerprint_covers_everything_a_run_executes() -> None:
    covered = {str(path.relative_to(runner.ROOT)) for path in runner.code_files()}
    for wanted in (
        "src/bap/match/__init__.py",
        "src/bap/extract/prompts/llm-text.txt",
        "src/bap/db/migrations/003_reservations.sql",
        "services/gateway/__init__.py",
        "chaos/runner.py",
        "uv.lock",
    ):
        assert wanted in covered
    assert "chaos/report.py" not in covered


def test_nothing_is_written_once_the_code_has_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    todo = fake_runner(monkeypatch)
    results = tmp_path / "runs.jsonl"
    FakeLane.script[:] = [{}]

    measured = start(todo, results, "another code")

    assert measured.code_changed
    assert not runner.finished(results, "another code")


# C5: what is counted


def test_a_doubled_rival_counts_and_a_fault_that_did_not_strike_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    todo = fake_runner(monkeypatch)
    results = tmp_path / "runs.jsonl"
    code = runner.fingerprint()
    FakeLane.script[:] = [{"struck": False}, {"rival": Outcome.DUPLICATE}]

    start(todo, results, code)
    assert runner.remaining(todo, results, code) == todo  # not struck: to be run again
    first = totals(todo, results, code)
    assert totals_of(first)["struck"] == 0
    assert totals_of(first)["posted_once"] == 0
    assert workflow_of(first)["bad_runs"]

    start(todo, results, code)
    again = totals_of(totals(todo, results, code))
    assert again["runs"] == 1
    assert again["struck"] == 1
    assert again["clean"] == 0
    assert again["duplicate_rate_upper_95"] == 1.0


def workflow_of(body: dict[str, JsonValue]) -> dict[str, JsonValue]:
    systems = TypeAdapter(dict[str, dict[str, JsonValue]]).validate_python(body["systems"])
    return systems["workflow"]


def totals_of(body: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return TypeAdapter(dict[str, JsonValue]).validate_python(workflow_of(body)["totals"])


# C6


def test_a_discrepant_run_is_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    todo = fake_runner(monkeypatch)
    results = tmp_path / "runs.jsonl"
    code = runner.fingerprint()
    FakeLane.script[:] = [{"outcome": Outcome.DISCREPANT}]

    start(todo, results, code)

    listed = workflow_of(totals(todo, results, code))["bad_runs"]
    assert "discrepant" in json.dumps(listed)


# C8


async def test_a_probe_that_gives_up_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("chaos.probe.HOLD_FOR", 0.05)
    arm(tmp_path, {"run": "r", "point": "p", "occurrence": 1, "action": "deliver", "after": 0})

    await probe_of(tmp_path)("p")

    assert (tmp_path / GAVE_UP).exists()


# D1: a bad result stands, whether or not its fault struck


def test_a_bad_run_whose_fault_did_not_strike_is_final_and_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    todo = fake_runner(monkeypatch)
    results = tmp_path / "runs.jsonl"
    code = runner.fingerprint()
    FakeLane.script[:] = [{"outcome": Outcome.DUPLICATE, "struck": False}]

    start(todo, results, code)

    assert runner.remaining(todo, results, code) == []
    found = totals_of(totals(todo, results, code))
    assert (found["struck"], found["bad_unstruck"], found["clean"]) == (0, 1, 0)
    assert (found["duplicate"], found["doubled"]) == (1, 1)
    assert found["duplicate_rate_upper_95"] == 1.0
    assert "fault_not_reached" in json.dumps(workflow_of(totals(todo, results, code))["bad_runs"])


def test_a_later_clean_run_does_not_replace_a_bad_one(tmp_path: Path) -> None:
    results = tmp_path / "runs.jsonl"
    [job] = runner.jobs(
        dict.fromkeys(Group, 1), ["single/dispatch:before_send/late_beyond"], ["workflow"]
    )
    bad = asdict(record(job, outcome=Outcome.LOST, struck=False))
    clean = asdict(record(job))
    results.write_text("".join(json.dumps(x | {"code": "c"}) + "\n" for x in (bad, clean)))

    assert runner.finished(results, "c")[job.key]["outcome"] == "lost"


# D2: a read outage explains a hold, and nothing wider does


def test_a_read_outage_before_anything_was_sent_explains_a_hold() -> None:
    gave_up = facts([]) | {"books": [{"job": {"status": "failed"}}], "deliveries": []}

    assert outcome(gave_up | {"outage": True, "sends": 0}) is Outcome.HELD
    assert outcome(gave_up | {"outage": False, "sends": 0}) is Outcome.HELD_UNEXPLAINED
    assert outcome(gave_up | {"outage": True, "sends": 1}) is Outcome.HELD_UNEXPLAINED


# An approval that led nowhere


def test_an_approval_after_which_the_invoice_did_not_go_on_is_not_a_hold() -> None:
    held = [Delivery(status="COMPLETED", state="held", reason="rejected by Claire")]
    approved: list[object] = [
        ["system", "asked", {"kind": "review", "question": 1, "reason": "quantity"}],
        ["Claire", "approved", {"kind": "review", "question": 1, "asked_because": "quantity"}],
    ]
    again: list[object] = [
        ["system", "asked", {"kind": "review", "question": 2, "reason": "quantity"}],
        ["Claire", "rejected", {"kind": "review", "question": 2}],
    ]

    def judged(events: list[object]) -> Outcome:
        found = facts([], ("void",), events, held, held_explained=True)
        found["plan"] = {"cancels": False, "takeover": False, "held_explained": True} | {
            "review_first": True
        }
        return outcome(found)

    assert judged([*approved, *again]) is Outcome.HELD_UNEXPLAINED
    assert judged(again) is Outcome.HELD_UNEXPLAINED  # no approval was ever taken
    for reason in ("changed before posting", "posting refused", "ready -> void"):
        assert judged([*approved, ["system", reason, {}], *again]) is Outcome.HELD, reason
    new_question = ["system", "asked", {"kind": "review", "question": 2, "reason": "earlier run"}]
    assert judged([*approved, new_question, again[1]]) is Outcome.HELD


# D3: the code that is hashed is the code that runs


def test_it_refuses_to_start_with_another_checkout_of_the_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(*_: object) -> None:
        raise AssertionError("it started")

    monkeypatch.setattr(runner, "run", never)
    monkeypatch.setattr(bap, "__file__", str(tmp_path / "src/bap/__init__.py"))
    argv = ["chaos", "run", "--cells", "none", "--results", str(tmp_path / "r.jsonl")]
    monkeypatch.setattr(sys, "argv", [*argv, "--out", str(tmp_path / "out.json")])
    monkeypatch.setattr(entry, "stop_on_signals", lambda: None)

    with pytest.raises(SystemExit) as refused:
        entry.main()

    assert refused.value.code == 2
