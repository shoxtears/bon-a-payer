"""What became of an invoice, and what the ledger as a whole breaks. No I/O.

Two rules, both from the ERP's closed journal and our database rows: each invoice ends in one
allowed way, with what a person is shown and what was booked compared, and over all entries no
goods are billed beyond what was accepted and no supplier has two entries with one number, unless
a person approved that exact case.

Nothing here asks the workflow or the loop what it thinks happened. ``judge_facts`` works from
what a result line stores, so a run can be judged again.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel

from bap.match.normalise import reference
from chaos.invoices import ACCEPTED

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
    WORKER_FAILED = "worker_failed"
    """The worker process ended by itself."""
    WORKFLOW_FAILED = "workflow_failed"
    """A delivery ended as no delivery of this cell may."""
    HELD_UNEXPLAINED = "held_unexplained"
    """Held, in a cell in which nothing is a reason to hold."""


BAD = (
    Outcome.DUPLICATE,
    Outcome.LOST,
    Outcome.INCONSISTENT,
    Outcome.WRONG_ENTRY,
    Outcome.UNRESOLVED_UNSEEN,
    Outcome.WORKER_FAILED,
    Outcome.WORKFLOW_FAILED,
    Outcome.HELD_UNEXPLAINED,
)
# What the ledger shows stands, whatever else went wrong in a run.
_DOUBLED = (Outcome.DUPLICATE, Outcome.WRONG_ENTRY)


@dataclass(frozen=True)
class Entry:
    """A line of the ERP's closed journal."""

    number: str
    supplier: str
    issued: date
    currency: str
    net: Decimal
    vat: Decimal
    total: Decimal
    lines: tuple[tuple[str, str, Decimal, Decimal], ...]
    """(order number, article, quantity, unit price) as booked."""


@dataclass(frozen=True)
class Invoice:
    """An invoice as the harness made it: what a booking of it has to say."""

    number: str
    supplier: str
    issued: date
    currency: str
    net: Decimal
    vat: Decimal
    total: Decimal
    quantities: Mapping[str, Decimal]
    """Per article."""
    prices: Mapping[str, Decimal]
    """Per article."""


class _Booked(BaseModel):
    NO_CDE: str
    CODE_ART: str
    QTE: Decimal
    PU_HT: Decimal


class _Line(BaseModel):
    """A line of the ERP's journal, as far as the judge reads it."""

    NO_FACT: str
    CODE_FRS: str
    DT_FACT: str
    DEV: str
    MT_HT: Decimal
    MT_TVA: Decimal
    MT_TTC: Decimal
    LIGNES: list[_Booked]


def entry_of(line: object) -> Entry:
    row = _Line.model_validate(line)
    booked = tuple((x.NO_CDE, x.CODE_ART, x.QTE, x.PU_HT) for x in row.LIGNES)
    issued = date.fromisoformat(row.DT_FACT)
    return Entry(
        row.NO_FACT, row.CODE_FRS, issued, row.DEV, row.MT_HT, row.MT_TVA, row.MT_TTC, booked
    )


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
        for order, article, quantity, _ in entry.lines:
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
class Delivery:
    """What became of one workflow that received an invoice."""

    status: str
    """Temporal's: ``COMPLETED``, ``RUNNING``, ``FAILED``, ``CANCELED``, ``TERMINATED``..."""
    state: str = ""
    """The final state of a completed one."""
    reason: str = ""
    """Why it ended so, or how it failed."""
    phase: str = ""
    """Of a running one, with the question and the attempt it shows."""
    question: int = 0
    attempt: int = 0
    invoice: int = 0
    """Which invoice of the run it received."""


@dataclass(frozen=True)
class Books:
    """What our database says about one invoice."""

    confirmed: bool = False
    unresolved: bool = False
    unseen: bool = False
    """Unresolved, and no running delivery has the question about this attempt open."""
    discrepant: bool = False
    held: bool = False
    """A durable record shows the invoice to a person."""
    stranded: bool = False
    """A posting is ``dispatched``, or ``ready`` with no run left that would send it."""


def books_of_workflow(
    postings: Sequence[tuple[str, int]], events: Sequence[Event], deliveries: Sequence[Delivery]
) -> Books:
    """``postings`` are (state, attempt) of the invoice's rows, ``events`` and ``deliveries``
    those of every workflow that received it, the events oldest first.
    """
    rejected = any(actor != "system" and action == "rejected" for actor, action, _ in events)
    # A copy that is held because another delivery posts holds nothing by itself.
    refusals = {data.get("reason") for _, action, data in events if action == "posting refused"}
    held_itself = any(d.state == "held" and d.reason not in refusals for d in deliveries)
    asked = _open_ledger_questions(events)
    answerable = {
        d.attempt
        for d in deliveries
        if d.status == "RUNNING" and d.phase == "unresolved" and d.attempt in asked
    }
    unresolved = [attempt for state, attempt in postings if state == "unresolved"]
    states = [state for state, _ in postings]
    running = any(d.status == "RUNNING" for d in deliveries)
    return Books(
        confirmed="confirmed" in states,
        unresolved=bool(unresolved),
        unseen=any(attempt not in answerable for attempt in unresolved),
        discrepant="discrepant" in states,
        held=rejected or held_itself,
        stranded="dispatched" in states or ("ready" in states and not running),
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


def workflow_failed(
    deliveries: Sequence[Delivery], events: Sequence[Event], cancels: bool, takeover: bool
) -> bool:
    """Whether a delivery is left in a way that nothing in the cell accounts for."""
    ledger = _open_ledger_questions(events)
    reviews = {
        data.get("question")
        for _, action, data in events
        if action == "asked" and data.get("kind") == "review"
    }
    for position, delivery in enumerate(deliveries):
        match delivery.status:
            case "COMPLETED":
                continue
            case "CANCELED" if cancels:
                continue
            case "TERMINATED" if takeover and position == 0:
                continue
            case "RUNNING" if delivery.phase == "unresolved" and delivery.attempt in ledger:
                continue
            case "RUNNING" if delivery.phase == "awaiting_review" and delivery.question in reviews:
                continue
            case _:
                return True
    return False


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
    prices: set[tuple[str, Decimal]] = set()
    for _, article, quantity, price in entry.lines:
        quantities[article] += quantity  # pyright: ignore[reportArgumentType]
        prices.add((article, price))
    header = (entry.supplier, entry.number, entry.issued, entry.currency)
    return (
        header == (invoice.supplier, invoice.number, invoice.issued, invoice.currency)
        and (entry.net, entry.vat, entry.total) == (invoice.net, invoice.vat, invoice.total)
        and dict(quantities) == dict(invoice.quantities)
        and prices == set(invoice.prices.items())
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


# --- from the stored facts of a run -----------------------------------------------------------


class _Job(BaseModel):
    status: str


class _Rows(BaseModel):
    """What our database holds about one invoice: rows of a workflow, or the loop's job."""

    postings: list[tuple[str, int, str]] = []
    events: list[Event] = []
    job: _Job | None = None


class _Plan(BaseModel):
    cancels: bool
    takeover: bool
    held_explained: bool
    """The cell has a rival, a refusal, a cancellation or a second delivery."""
    review_first: bool = False
    """A person approves the first delivery."""


class Facts(BaseModel):
    invoices: list[Invoice]
    journal: list[object]
    commits: int
    books: list[_Rows]
    trails: list[list[Event]]
    """The events of each workflow id, for the numbers of the questions."""
    deliveries: list[Delivery]
    plan: _Plan
    worker_failed: bool = False
    outage: bool = False
    """The planned failure of the ERP's reads was met."""
    sends: int = 0
    """Bookings the ERP received."""


@dataclass(frozen=True)
class Verdict:
    outcomes: list[Outcome]
    breaches: list[Breach]
    """What the ledger as a whole breaks and no person approved."""
    entries: int
    """Ledger entries of the first invoice."""


_ACCEPTED: dict[Place, Decimal] = {("CDE-1", "VIS-8"): Decimal(ACCEPTED)}


def _breaches_of(facts: Facts, ledger: Sequence[Entry]) -> list[Breach]:
    allowed: set[Breach] = set()
    for trail in facts.trails:
        allowed |= approved_breaches(trail)
    return [b for b in breaches(ledger, _ACCEPTED) if b not in allowed]


# What a workflow writes when it does not go on with an approved invoice.
_STOPPED = ("changed before posting", "posting refused", "ready -> void")


def _went_on(events: Sequence[Event]) -> bool:
    """Whether a person's approval was taken and led to a posting step, or to a new reason."""
    for position, (actor, action, data) in enumerate(events):
        if actor != "system" and action == "approved":
            return any(
                later in (*_STOPPED, "posting created")
                or (later == "asked" and why.get("reason") != data.get("asked_because"))
                for _, later, why in events[position + 1 :]
            )
    return False


def judge_facts(stored: Mapping[str, object]) -> Verdict:
    facts = Facts.model_validate(stored)
    ledger = [entry_of(line) for line in facts.journal]
    books: list[Books] = []
    for position, rows in enumerate(facts.books):
        if rows.job:
            books.append(books_of_job(rows.job.status))
            continue
        ours = [d for d in facts.deliveries if d.invoice == position]
        states = [(state, attempt) for state, attempt, _ in rows.postings]
        books.append(books_of_workflow(states, rows.events, ours))
    invoices = list(zip(facts.invoices, books, strict=True))
    outcomes = judge_run(ledger, invoices, facts.commits)
    events = [event for rows in facts.books for event in rows.events]
    # A dispatch that did not send gives a person a reason to reject. So does an ERP that could
    # not be read, as long as nothing had been sent.
    explained = (
        facts.plan.held_explained
        or (facts.outage and not facts.sends)
        or any(a == "ready -> void" for _, a, _ in events)
    )
    if not explained:
        outcomes = [Outcome.HELD_UNEXPLAINED if o is Outcome.HELD else o for o in outcomes]
    if (
        facts.plan.review_first
        and outcomes[0] is Outcome.HELD
        and not any(map(_went_on, facts.trails))
    ):
        outcomes[0] = Outcome.HELD_UNEXPLAINED
    plan = facts.plan
    if outcomes[0] not in _DOUBLED:
        if facts.worker_failed:
            outcomes[0] = Outcome.WORKER_FAILED
        elif workflow_failed(facts.deliveries, events, plan.cancels, plan.takeover):
            outcomes[0] = Outcome.WORKFLOW_FAILED
    found = entries_of(ledger, facts.invoices)
    return Verdict(outcomes, _breaches_of(facts, ledger), len(found[0]))


def ledger_findings(stored: Mapping[str, object]) -> list[str]:
    """What the ledger alone shows to be wrong, for a run that cannot be judged as a whole."""
    facts = Facts.model_validate(stored)
    ledger = [entry_of(line) for line in facts.journal]
    found = entries_of(ledger, facts.invoices)
    findings: list[str] = []
    if any(len(entries) > 1 for entries in found):
        findings.append(Outcome.DUPLICATE)
    wrong = any(
        not booked_as_invoiced(entry, invoice)
        for entries, invoice in zip(found, facts.invoices, strict=True)
        for entry in entries
    )
    if wrong or not sum(map(len, found)) == len(ledger) == facts.commits:
        findings.append(Outcome.WRONG_ENTRY)
    return findings + [str(b) for b in _breaches_of(facts, ledger)]
