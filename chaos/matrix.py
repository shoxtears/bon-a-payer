"""The cells: a point of a run crossed with a fault, and why some cannot happen. No I/O.

A *single* cell strikes one fault at one point. A *pair* cell kills the worker at a point of the
dispatch or of the reconciliation while the ERP misbehaves on the booking. A *cancel* cell
cancels the workflow while it reconciles and, in all but one column, delivers the invoice again
once the cancelled run has ended.
The rows ``adopt`` are a new run taking up what an earlier run of the same workflow left.
"""

from dataclasses import dataclass, replace
from enum import StrEnum

from bap.workflow.probes import Point

SYSTEMS = ("workflow", "naive retry", "search then retry", "wait then search")
COMMIT_DELAY = 2.0
"""The ERP's documented limit, in the matrix. 30 s in production."""


class Group(StrEnum):
    SINGLE = "single"
    PAIR = "pair"
    CANCEL = "cancel"


@dataclass(frozen=True)
class Cell:
    group: Group
    row: str
    column: str

    @property
    def id(self) -> str:
        return f"{self.group}/{self.row}/{self.column}"


@dataclass(frozen=True)
class Strike:
    """What the probe inside the worker process does when the run reaches ``point``."""

    action: str
    """``kill``, ``deliver`` (the harness delivers the document again) or ``reads``."""
    point: str
    occurrence: int = 1
    after: float = 0.0
    """Seconds after the point was reached, for a moment at which no activity runs."""


@dataclass(frozen=True)
class Plan:
    strike: Strike | None = None
    harness: str = ""
    """``waiting`` or ``finished``: the harness strikes itself, when the run is in that state."""
    alone: bool = False
    """After the cancellation the invoice is not delivered again."""
    takeover: bool = False
    """A first run is terminated while it reconciles, and the strike is in the run after it."""
    action: str = ""
    """``kill``, ``same``, ``new``, ``rival_number``, ``rival_total``, ``cancel`` or ``reads``."""
    behaviour: str = "none"
    """The ERP's fault on the booking, by its admin name."""
    delay: float | None = None
    repeats: int = 1
    """How many bookings in a row meet the behaviour."""
    review_first: bool = False
    """A check fails, so a person is asked and approves."""
    reads: str = ""
    """``500`` or ``timeout``: how the ERP's reads fail."""
    reads_for: float = 0.0


# --- rows -------------------------------------------------------------------------------------

STEP_ROWS = {
    f"{step}:{side}": Point(f"{step}:{side}")
    for step in ("receive", "parse", "extract", "verify", "match", "decide")
    for side in ("before", "after")
}
ADOPT_ROWS = {"adopt:before": Point.ADOPT_BEFORE, "adopt:after": Point.ADOPT_AFTER}
WAIT_ROWS = ("wait:before", "wait:during", "wait:after")
PREPARE_ROWS: dict[str, str] = {
    "prepare:before": Point.PREPARE_BEFORE,
    # Between the look at the books and the reservation. The harness strikes from the checks.
    "prepare:between": "prepare:between",
    "prepare:after": Point.PREPARE_AFTER,
}
DISPATCH_ROWS = {
    "dispatch:before": Point.DISPATCH_BEFORE,
    "dispatch:after_mark": Point.AFTER_MARK,
    "dispatch:before_send": Point.BEFORE_SEND,
    "dispatch:after_send": Point.AFTER_SEND,
    "dispatch:before_settle": Point.BEFORE_SETTLE,
    "dispatch:after": Point.DISPATCH_AFTER,
}
RECONCILE_ROWS = ("reconcile:before", "reconcile:after", "reconcile:between")
ROWS = (
    *ADOPT_ROWS,
    *STEP_ROWS,
    *WAIT_ROWS,
    *PREPARE_ROWS,
    *DISPATCH_ROWS,
    *RECONCILE_ROWS,
    "finished",
)
PAIR_ROWS = (*DISPATCH_ROWS, *RECONCILE_ROWS)

# --- columns ----------------------------------------------------------------------------------

# column -> (the ERP's fault, its delays in seconds, one per repetition in turn)
BEHAVIOURS: dict[str, tuple[str, tuple[float | None, ...]]] = {
    "lost_response": ("drop_response", (None,)),
    "lost_request": ("lost_request", (None,)),
    "late_within": ("late_commit", (0.3, 1.0, 1.7)),
    # Past the commit delay plus our margin of 4 s, so that the search gives up first.
    "late_beyond": ("late_commit", (8.0, 9.0, 10.0)),
    "timeout_commit": ("timeout", (2.5,)),
    "timeout_no_commit": ("timeout_no_commit", (2.5,)),
    "500_before": ("error_500_before", (None,)),
    "500_after": ("error_500_after", (None,)),
    # Booked, then refused with a code that the ERP does not document.
    "422_after": ("error_422_after", (None,)),
    "rejection": ("reject", (None,)),
}
KILL = "sigkill"
REDELIVERIES = {"redeliver_same": "same", "redeliver_new": "new"}
# A second, different invoice for the same goods: under a new number with the same quantities,
# or under the same number with another total.
RIVALS = ("rival_number", "rival_total")
READ_FAULTS = {"reads_500": "500", "reads_timeout": "timeout"}
COLUMNS = (KILL, *REDELIVERIES, *RIVALS, *BEHAVIOURS, *READ_FAULTS)
# The other two are the first one's case in which the request never reached the ERP. The
# cancelled run follows its posting and is unresolved: in one a person answers from the closed
# ledger and the invoice is delivered again, in the other nobody answers.
CANCELS = ("cancel", "cancel_lost_request", "cancel_no_redelivery")
LOST_CANCELS = CANCELS[1:]

# A short outage that retries get over, and one longer than the reconciliation window.
OUTAGES = (1.5, 8.0)
NOT_COMMITTED = ("lost_request", "timeout_no_commit", "500_before")
FOUND_AT_ONCE = ("lost_response", "timeout_commit", "500_after", "422_after")
NO_ANSWER = tuple(name for name in BEHAVIOURS if name != "rejection")


def cells() -> list[Cell]:
    singles = [Cell(Group.SINGLE, row, column) for row in ROWS for column in COLUMNS]
    pairs = [Cell(Group.PAIR, row, column) for row in PAIR_ROWS for column in BEHAVIOURS]
    cancels = [Cell(Group.CANCEL, row, column) for row in RECONCILE_ROWS for column in CANCELS]
    return singles + pairs + cancels


# --- what cannot happen -----------------------------------------------------------------------


def not_applicable(system: str, cell: Cell) -> str | None:
    """Why this cell cannot happen to this system, or None if it can."""
    reason = _missing_step(system, cell.row)
    if reason:
        return reason
    if cell.group is Group.PAIR:
        return _pair(system, cell)
    if cell.group is Group.CANCEL:
        if system == "workflow":
            return None
        return "a plain loop has no run that can be cancelled without killing its process"
    if cell.column == KILL:
        if cell.row == "finished":
            return "the run is over, so no process is working on the invoice to be killed"
        return None
    if cell.column in REDELIVERIES or cell.column in RIVALS:
        return None
    if cell.column in BEHAVIOURS:
        if cell.row == "dispatch:before_send":
            return None
        return (
            "the ERP chooses this behaviour for a booking request; it is armed on the row "
            "dispatch:before_send; the pairs combine it with a kill at each point of the dispatch"
        )
    if system in ("search then retry", "wait then search") and cell.row == "reconcile:between":
        return (
            "after an empty search this loop sends again at once; it reads nothing more "
            "unless that send fails too, and only one fault is armed"
        )
    return _reads(cell.row)


def _missing_step(system: str, row: str) -> str | None:
    if system == "workflow":
        return None
    if row in ADOPT_ROWS:
        return "this loop has no runs: a restart resumes its job and takes nothing over"
    if row == "prepare:between":
        return "this loop reserves nothing: it has no moment between a look and a reservation"
    if row in WAIT_ROWS:
        return "this loop has no review: it never waits for a person"
    if system == "naive retry" and row in RECONCILE_ROWS:
        return "this loop never searches the ERP"
    return None


def _pair(system: str, cell: Cell) -> str | None:
    row, column = cell.row, cell.column
    before_send = ("dispatch:before", "dispatch:after_mark", "dispatch:before_send")
    if row in before_send and system == "workflow":
        return (
            "the worker dies before the booking leaves and the workflow does not send it again, "
            "so no booking request reaches the ERP and its fault cannot happen"
        )
    if row in ("dispatch:before_settle", "dispatch:after") and system != "workflow":
        if column == "rejection" and row == "dispatch:before_settle":
            return "every attempt is refused, so the loop never holds an entry number to record"
        return None
    if row == "dispatch:before_settle" and column in NO_ANSWER:
        return "the client gets no entry number and no refusal, so there is nothing to record"
    if row in RECONCILE_ROWS:
        if column == "rejection":
            if system == "workflow":
                return "a refusal settles the posting at once, so it is never reconciled"
            return None
        if row == "reconcile:between" and column in FOUND_AT_ONCE:
            return (
                "the entry is committed at once, so the first search finds it and is the only one"
            )
        if system == "wait then search" and row == "reconcile:between" and column == "late_within":
            return (
                "this loop looks only after the promised delay is over, so an entry that was "
                "booked late but in time is there at its first search, which is the only one"
            )
    return None


def _reads(row: str) -> str | None:
    # An adopted posting is reconciled next.
    reading = ("adopt:after", "match:before", "prepare:before", "reconcile:before")
    if row in (*reading, "reconcile:between"):
        return None
    if row == "reconcile:after":
        return (
            "no read is made between the end of a search and the next one; "
            "an outage starting here is the cell reconcile:between"
        )
    return (
        "no read of the ERP is under way or about to start in this step; an outage is armed "
        "on the rows just before the reads: match, prepare and reconcile"
    )


def reached(plan: Plan, own: bool, erp_fault: bool) -> bool:
    """Whether a run met every fault of its plan. ``own`` is the kill, the delivery or the
    outage that the harness caused, ``erp_fault`` what the ERP's audit trail says it did to a
    booking."""
    return own and (plan.behaviour == "none" or erp_fault)


# --- what a cell does -------------------------------------------------------------------------


def plan(system: str, cell: Cell, rep: int) -> Plan:
    """What to arm for repetition ``rep`` of a cell that applies."""
    assert not_applicable(system, cell) is None
    behaviour = _behaviour_of(system, cell)
    kind, delays = BEHAVIOURS[behaviour] if behaviour else ("none", (None,))
    delay = delays[rep % len(delays)]
    searched_again = cell.row == "reconcile:between" or cell.group is Group.CANCEL
    if searched_again and delay is not None and kind == "late_commit":
        # A commit sooner than the first search would settle the posting there and then. On a
        # loaded machine that search is late, so the commit is close to the documented limit.
        delay = max(delay, COMMIT_DELAY - 0.1)
    takeover = cell.row == "adopt:after"
    if takeover and delay is not None and kind == "late_commit":
        delay = max(delay, 1.7)  # still in flight when the first run is terminated
    # A refusal stays: a supplier that is blocked is still blocked at the next attempt.
    repeats = 6 if behaviour == "rejection" else 1
    action = _action_of(cell)
    base = Plan(
        action=action,
        behaviour=kind,
        delay=delay,
        repeats=repeats,
        review_first=cell.row in WAIT_ROWS,
        takeover=takeover,
        alone=cell.column == "cancel_no_redelivery",
    )
    if cell.column in READ_FAULTS and cell.group is Group.SINGLE:
        base = replace(base, reads=READ_FAULTS[cell.column], reads_for=OUTAGES[rep % 2])
    if not action:
        return base
    if cell.row == "wait:during":
        return replace(base, harness="waiting")
    if cell.row == "finished":
        return replace(base, harness="finished")
    return replace(base, strike=_strike(system, cell.row, action))


def _behaviour_of(system: str, cell: Cell) -> str:
    if cell.group is Group.PAIR or cell.column in BEHAVIOURS:
        return cell.column
    if cell.column in LOST_CANCELS:
        return "lost_request"
    if cell.row in (*RECONCILE_ROWS, "adopt:after"):
        # Without a lost response nothing is ever reconciled. A commit that comes a little
        # later also leaves room for a second search. A loop that waits out the delay finds
        # that commit at once: only a request that never arrived leaves its search empty.
        if system == "wait then search" and cell.row == "reconcile:between":
            return "lost_request"
        return "late_within"
    return ""


def _action_of(cell: Cell) -> str:
    if cell.group is Group.PAIR or cell.column == KILL:
        return "kill"
    if cell.column in REDELIVERIES:
        return REDELIVERIES[cell.column]
    if cell.column in CANCELS:
        return "cancel"
    if cell.column in RIVALS:
        return cell.column
    return "reads" if cell.column in READ_FAULTS else ""


def _strike(system: str, row: str, action: str) -> Strike:
    # A delivery and a cancellation are the harness's to do, while the probe holds the run.
    name = action if action in ("kill", "reads") else "deliver"
    steps = ADOPT_ROWS | STEP_ROWS | PREPARE_ROWS | DISPATCH_ROWS
    if row in steps:
        return Strike(name, steps[row])
    if row == "wait:before":
        # The notes of a run that asks: decided, asked, approved. This is after "asked".
        return Strike(name, Point.RECORD_AFTER, occurrence=2)
    if row == "wait:after":
        return Strike(name, Point.RECORD_BEFORE, occurrence=3)
    if row == "reconcile:before":
        return Strike(name, Point.RECONCILE_BEFORE)
    if row == "reconcile:after":
        return Strike(name, Point.RECONCILE_AFTER)
    assert row == "reconcile:between"
    if system == "workflow":
        # The wait between two searches is a timer in Temporal: strike shortly after the
        # first search has returned.
        return Strike(name, Point.RECONCILE_AFTER, after=0.25)
    return Strike(name, "reconcile:between")
