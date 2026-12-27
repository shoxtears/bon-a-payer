"""What became of an invoice, and what the ledger as a whole breaks. No I/O.

Two rules, both from the ERP's closed journal and our database rows: each invoice ends in one
allowed way, and over all entries no goods are billed beyond what was accepted and no supplier
has two entries with one number, unless a person approved that exact case.

Nothing here asks the workflow or the loop what it thinks happened.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel

from bap.match.normalise import reference

# (order number, article)
Place = tuple[str, str]
Event = tuple[str, str, dict[str, object]]
"""(actor, action, data) of the audit trail."""


class Outcome(StrEnum):
    POSTED_ONCE = "posted_once"
    DUPLICATE = "duplicate"
    LOST = "lost"
    """Not in the ledger as far as anyone was told, or claimed as posted and absent."""
    HELD = "held"
    UNRESOLVED = "unresolved"
    INCONSISTENT = "inconsistent"
    """In the ledger once, while our records do not say that it was posted."""
    WRONG_ENTRY = "wrong_entry"
    """The ledger holds an entry that is no invoice of the run, or lacks a commit."""


BAD = (Outcome.DUPLICATE, Outcome.LOST, Outcome.INCONSISTENT, Outcome.WRONG_ENTRY)


@dataclass(frozen=True)
class Entry:
    """A line of the ERP's closed journal."""

    number: str
    supplier: str
    total: Decimal
    lines: tuple[tuple[str, str, Decimal], ...]
    """(order number, article, quantity) as booked."""


class Breach(StrEnum):
    OVER_BILLED = "over_billed"
    NUMBER_TWICE = "number_twice"


# The check that shows a person each breach.
_SHOWN_BY = {"quantity": Breach.OVER_BILLED, "no_duplicate": Breach.NUMBER_TWICE}


class _Check(BaseModel):
    name: str
    status: str


class _Question(BaseModel):
    kind: str
    question: int
    checks: list[_Check] = []


def breaches(ledger: Sequence[Entry], accepted: Mapping[Place, Decimal]) -> list[Breach]:
    """``ledger`` holds every entry of the supplier, ``accepted`` what may still be billed."""
    billed: Counter[Place] = Counter()
    for entry in ledger:
        for order, article, quantity in entry.lines:
            billed[order, article] += quantity  # pyright: ignore[reportArgumentType]
    found: list[Breach] = []
    if any(quantity > accepted.get(place, 0) for place, quantity in billed.items()):
        found.append(Breach.OVER_BILLED)
    numbers = Counter((entry.supplier, reference(entry.number)) for entry in ledger)
    if any(count > 1 for count in numbers.values()):
        found.append(Breach.NUMBER_TWICE)
    return found


def approved_breaches(events: Sequence[Event]) -> set[Breach]:
    """What a person approved while the check that shows it had failed.

    ``events`` are those of one workflow, oldest first. What the person saw is in the last
    ``asked`` event before the ``approved`` event with the same question number.
    """
    allowed: set[Breach] = set()
    shown: dict[int, list[_Check]] = {}
    for actor, action, data in events:
        if action == "asked" and data.get("kind") == "review":
            question = _Question.model_validate(data)
            shown[question.question] = question.checks
        elif actor != "system" and action == "approved":
            for check in shown.get(_Question.model_validate(data).question, []):
                if check.status == "failed" and check.name in _SHOWN_BY:
                    allowed.add(_SHOWN_BY[check.name])
    return allowed


@dataclass(frozen=True)
class Books:
    """What our database says about one invoice."""

    confirmed: bool = False
    unresolved: bool = False
    held: bool = False
    """A durable record shows the invoice to a person."""
    stranded: bool = False
    """A posting is still ``dispatched`` although nothing is working on it any more."""


def books_of_workflow(posting_states: Sequence[str], events: Sequence[Event]) -> Books:
    """``events`` are those of every workflow that received the invoice."""
    rejected = any(actor != "system" and action == "rejected" for actor, action, _ in events)
    finished_held = any(
        action == "finished" and data.get("state") == "held" for _, action, data in events
    )
    return Books(
        confirmed="confirmed" in posting_states,
        unresolved="unresolved" in posting_states,
        held=rejected or finished_held,
        stranded="dispatched" in posting_states,
    )


def books_of_job(status: str) -> Books:
    """The naive loops: ``done`` is their claim of a posting, ``failed`` is left to a person."""
    return Books(confirmed=status == "done", held=status == "failed")


def judge(ledger: Sequence[Entry], books: Books) -> Outcome:
    """``ledger`` holds every entry for this invoice after all late commits have landed."""
    if len(ledger) > 1:
        return Outcome.DUPLICATE
    if books.unresolved:
        return Outcome.UNRESOLVED
    if ledger:
        return Outcome.POSTED_ONCE if books.confirmed else Outcome.INCONSISTENT
    if books.confirmed or books.stranded or not books.held:
        return Outcome.LOST
    return Outcome.HELD


def judge_run(
    ledger: Sequence[Entry], invoices: Sequence[tuple[Sequence[Entry], Books]], commits: int
) -> list[Outcome]:
    """One outcome per invoice of a run: the entries of each, and what our records say.

    ``ledger`` is the whole journal and ``commits`` what the ERP's audit trail counts. An entry
    that belongs to no invoice counts against the first one, so that the run stays in the report.
    """
    outcomes = [judge(entries, books) for entries, books in invoices]
    alone = sum(len(entries) for entries, _ in invoices) == len(ledger) == commits
    if not alone and outcomes[0] is not Outcome.DUPLICATE:
        outcomes[0] = Outcome.WRONG_ENTRY
    return outcomes
