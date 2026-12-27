"""What became of an invoice, and what the ledger as a whole breaks. No I/O.

Two rules, both from the ERP's closed journal and our database rows: each invoice ends in one
allowed way, with what a person is shown and what was booked compared, and over all entries no
goods are billed beyond what was accepted and no supplier has two entries with one number, unless
a person approved that exact case.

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
    """The outcome is unknown and our database holds the open question to a person."""
    UNRESOLVED_UNSEEN = "unresolved_unseen"
    """The outcome is unknown and nobody is asked."""
    DISCREPANT = "discrepant"
    """In the ledger, and our records say that not as it was sent. Neither posted nor bad."""
    INCONSISTENT = "inconsistent"
    """In the ledger once, while our records do not say that it was posted."""
    WRONG_ENTRY = "wrong_entry"
    """The ledger holds an entry that is not the invoice as it was made, or lacks a commit."""


BAD = (
    Outcome.DUPLICATE,
    Outcome.LOST,
    Outcome.INCONSISTENT,
    Outcome.WRONG_ENTRY,
    Outcome.UNRESOLVED_UNSEEN,
)


@dataclass(frozen=True)
class Entry:
    """A line of the ERP's closed journal."""

    number: str
    supplier: str
    net: Decimal
    vat: Decimal
    total: Decimal
    lines: tuple[tuple[str, str, Decimal], ...]
    """(order number, article, quantity) as booked."""


@dataclass(frozen=True)
class Invoice:
    """An invoice as the harness made it: what a booking of it has to say."""

    number: str
    supplier: str
    net: Decimal
    vat: Decimal
    total: Decimal
    quantities: Mapping[str, Decimal]
    """Per article."""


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
    unseen: bool = False
    """Unresolved, and no question about this attempt is open."""
    discrepant: bool = False
    held: bool = False
    """A durable record shows the invoice to a person."""
    stranded: bool = False
    """A posting is still ``dispatched`` although nothing is working on it any more."""


def books_of_workflow(postings: Sequence[tuple[str, int]], events: Sequence[Event]) -> Books:
    """``postings`` are (state, attempt) of the invoice's rows, ``events`` those of every
    workflow that received it, oldest first.
    """
    rejected = any(actor != "system" and action == "rejected" for actor, action, _ in events)
    finished_held = any(
        action == "finished" and data.get("state") == "held" for _, action, data in events
    )
    asked = _open_ledger_questions(events)
    unresolved = [attempt for state, attempt in postings if state == "unresolved"]
    states = [state for state, _ in postings]
    return Books(
        confirmed="confirmed" in states,
        unresolved=bool(unresolved),
        unseen=any(attempt not in asked for attempt in unresolved),
        discrepant="discrepant" in states,
        held=rejected or finished_held,
        stranded="dispatched" in states,
    )


def _open_ledger_questions(events: Sequence[Event]) -> set[object]:
    """The attempts about which a person is asked and has not answered."""
    asked: set[object] = set()
    for _, action, data in events:
        if data.get("kind") != "ledger":
            continue
        if action == "asked":
            asked.add(data["question"])
        elif action == "ledger accepted":
            asked.discard(data["question"])
    return asked


def books_of_job(status: str) -> Books:
    """The naive loops: ``done`` is their claim of a posting, ``failed`` is left to a person."""
    return Books(confirmed=status == "done", held=status == "failed")


def judge(ledger: Sequence[Entry], books: Books) -> Outcome:
    """``ledger`` holds every entry for this invoice after all late commits have landed."""
    if len(ledger) > 1:
        return Outcome.DUPLICATE
    if books.discrepant:
        return Outcome.DISCREPANT if ledger else Outcome.LOST
    if books.unresolved:
        return Outcome.UNRESOLVED_UNSEEN if books.unseen else Outcome.UNRESOLVED
    if ledger:
        return Outcome.POSTED_ONCE if books.confirmed else Outcome.INCONSISTENT
    if books.confirmed or books.stranded or not books.held:
        return Outcome.LOST
    return Outcome.HELD


def entries_of(ledger: Sequence[Entry], invoices: Sequence[Invoice]) -> list[list[Entry]]:
    """The entries of each invoice, by number. The total decides between two with one number."""
    found: list[list[Entry]] = [[] for _ in invoices]
    for entry in ledger:
        same = [i for i, invoice in enumerate(invoices) if invoice.number == entry.number]
        if same:
            exact = [i for i in same if invoices[i].total == entry.total]
            found[(exact or same)[0]].append(entry)
    return found


def booked_as_invoiced(entry: Entry, invoice: Invoice) -> bool:
    quantities: Counter[str] = Counter()
    for _, article, quantity in entry.lines:
        quantities[article] += quantity  # pyright: ignore[reportArgumentType]
    return (
        entry.supplier == invoice.supplier
        and entry.number == invoice.number
        and (entry.net, entry.vat, entry.total) == (invoice.net, invoice.vat, invoice.total)
        and dict(quantities) == dict(invoice.quantities)
    )


def judge_run(
    ledger: Sequence[Entry], invoices: Sequence[tuple[Invoice, Books]], commits: int
) -> list[Outcome]:
    """One outcome per invoice of a run, each with what our records say about it.

    ``ledger`` is the whole journal and ``commits`` what the ERP's audit trail counts. An entry
    that belongs to no invoice counts against the first one, so that the run stays in the report.
    """
    found = entries_of(ledger, [invoice for invoice, _ in invoices])
    outcomes: list[Outcome] = []
    for entries, (invoice, books) in zip(found, invoices, strict=True):
        outcome = judge(entries, books)
        booked_wrong = len(entries) == 1 and not booked_as_invoiced(entries[0], invoice)
        if booked_wrong and outcome is not Outcome.DISCREPANT:
            outcome = Outcome.WRONG_ENTRY
        outcomes.append(outcome)
    alone = sum(map(len, found)) == len(ledger) == commits
    if not alone and outcomes[0] is not Outcome.DUPLICATE:
        outcomes[0] = Outcome.WRONG_ENTRY
    return outcomes
