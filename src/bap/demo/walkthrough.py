"""One lost answer under three programs: retry, search then retry, and ours.

``python -m bap.demo.walkthrough`` runs the three against the ERP simulator with the same fault
and prints what each did. ``--record`` also writes ``fixtures/demo/walkthrough.json`` and
``reports/walkthrough.md``. It needs Postgres and Temporal (``make up`` or ``make demo``).

The recording holds what happened. The counts are read from the fault matrix each time they are
shown. ``chaos`` is imported only to record: the image of the demo does not hold it.
"""

import argparse
import asyncio
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

from psycopg import AsyncConnection
from pydantic import BaseModel, TypeAdapter

from bap.contracts import Model
from bap.demo import files

RECORDING = files.FIXTURES / "walkthrough.json"
MATRIX = Path("reports/fault_matrix.json")
REPORT = Path("reports/walkthrough.md")
CELL_ROW, FAULT = "dispatch:before_send", "late_beyond"
"""The cell of the matrix that the recording runs: the ERP books the request it did not answer,
later than it promises."""


class System(StrEnum):
    """By the names of the matrix, in the order shown."""

    RETRY = "naive retry"
    SEARCH = "search then retry"
    OURS = "workflow"


NAMES = {
    System.RETRY: "No answer, so send it again",
    System.SEARCH: "No answer, so look in the ERP first, then send again",
    System.OURS: "Bon à payer: sends once, then looks, and asks a person if it cannot tell",
}


class Ending(StrEnum):
    ONCE = "once"
    TWICE = "twice"
    ASKED = "asked"
    MISSING = "missing"


class WalkStep(Model):
    at: float
    """Seconds after the first booking request."""
    by_erp: bool
    text: str
    times: int = 1
    until: float | None = None


class WalkEntry(Model):
    number: str
    invoice: str
    total: Decimal
    currency: str


class Run(Model):
    system: System
    steps: tuple[WalkStep, ...]
    ledger: tuple[WalkEntry, ...]
    """What the ERP holds after its day is closed."""
    asked: str | None
    """The question to a person that is open at the end."""


class Recording(Model):
    commit: str
    recorded_at: datetime
    promised_s: float
    """Longest delay the ERP states for a booking whose answer was lost, in this run."""
    booked_after_s: float
    runs: tuple[Run, ...]


# --- the ERP's audit trail as steps ------------------------------------------------------------


class Audit(BaseModel):
    at: datetime
    event: str
    method: str | None = None
    path: str | None = None


def steps_of(
    audit: Sequence[Audit], asked: tuple[float, str] | None = None
) -> tuple[WalkStep, ...]:
    """What was said to and done by the ERP. ``asked`` is when and why a person was asked."""
    seen = [e for e in audit if e.event != "request" or e.path == "/api/ecritures"]
    sends = [e for e in seen if e.event == "request" and e.method == "POST"]
    if not sends:
        return ()
    start = sends[0].at
    steps: list[WalkStep] = []
    booked = 0
    for position, event in enumerate(seen):
        at = round((event.at - start).total_seconds(), 1)
        previous = seen[position - 1] if position else None
        by_erp = False
        if event.event == "request" and event.method == "POST":
            following = seen[position + 1] if position + 1 < len(seen) else None
            again = " again" if event != sends[0] else ""
            answer = (
                "No answer comes back."
                if following and following.event == "fault"
                else "The ERP books it and answers with an entry number."
            )
            text = f"Sends the invoice to the ERP{again}. {answer}"
        elif event.event == "request":
            found = (
                f"finds {booked} {'entry' if booked == 1 else 'entries'}"
                if booked
                else "finds nothing"
            )
            text = f"Looks in the ERP for the invoice: {found}."
        elif event.event == "commit":
            booked += 1
            # A booking that is answered follows its request at once.
            if previous and previous.event == "request" and previous.method == "POST":
                continue
            by_erp, text = True, "The ERP books the request it did not answer."
        else:
            continue
        last = steps[-1] if steps else None
        if last and last.text == text:
            steps[-1] = last.model_copy(update={"times": last.times + 1, "until": at})
        else:
            steps.append(WalkStep(at=at, by_erp=by_erp, text=text))
    if asked:
        when, why = asked
        steps.append(WalkStep(at=round(when, 1), by_erp=False, text=f"Asks a person: {why}."))
        steps.sort(key=lambda step: step.at)
    return tuple(steps)


def ending_of(run: Run) -> Ending:
    if len(run.ledger) > 1:
        return Ending.TWICE
    if run.asked:
        return Ending.ASKED
    return Ending.ONCE if run.ledger else Ending.MISSING


# --- the matrix --------------------------------------------------------------------------------


class _Cell(BaseModel):
    cell: str
    runs: int = 0
    """Zero for a cell that cannot happen to the system."""
    duplicate: int = 0
    posted_once: int = 0
    unresolved: int = 0


class _Totals(BaseModel):
    runs: int
    duplicate: int
    unresolved: int


class _System(BaseModel):
    totals: _Totals
    cells: tuple[_Cell, ...]


class Matrix(BaseModel):
    generated_at: datetime
    git_commit: str
    systems: dict[str, _System]

    def column(self, system: System, column: str) -> _Cell:
        """All cells of one fault, over every point at which it was struck."""
        found = [c for c in self.systems[system].cells if c.cell.endswith(f"/{column}")]
        return _Cell(
            cell=column,
            runs=sum(c.runs for c in found),
            duplicate=sum(c.duplicate for c in found),
            posted_once=sum(c.posted_once for c in found),
            unresolved=sum(c.unresolved for c in found),
        )


# --- what is shown -----------------------------------------------------------------------------


class WalkColumn(Model):
    name: str
    ending: Ending
    steps: tuple[WalkStep, ...]
    ledger: tuple[WalkEntry, ...]
    verdict: str
    matrix: str
    """How often this ended in a double posting, from the fault matrix."""


class WalkthroughView(Model):
    intro: str
    columns: tuple[WalkColumn, ...]
    search: str
    """When "search, then retry" is right and which case breaks it."""
    ours: str
    recorded: str
    counted: str


def _verdict(run: Run) -> str:
    count = len(run.ledger)
    match ending_of(run):
        case Ending.TWICE:
            often = "twice" if count == 2 else f"{count} times"
            return f"Booked {often}."
        case Ending.ASKED:
            held = "once" if count == 1 else f"{count} times"
            return f"A question to a person is open. The ledger holds the invoice {held}."
        case Ending.ONCE:
            return "Booked once."
        case Ending.MISSING:
            return "Not booked."


def _tally(matrix: Matrix, system: System) -> str:
    total = matrix.systems[system].totals
    late = matrix.column(system, FAULT)
    text = (
        f"Booked twice in {total.duplicate} of {total.runs} runs of the full fault matrix, "
        f"and in {late.duplicate} of {late.runs} with this late booking."
    )
    if system is System.OURS:
        text += f" It ended with an open question in {total.unresolved} of {total.runs}."
    return text


def _search(matrix: Matrix) -> str:
    def twice(column: str) -> str:
        found = matrix.column(System.SEARCH, column)
        return f"{found.duplicate} of {found.runs}"

    return (
        "Looking first is right when what the search shows is final: the request never arrived, "
        "or the invoice is already booked. It breaks when the ERP books after the look: the "
        "search finds nothing, the program sends again, and the invoice is booked twice. "
        "Booked twice by this program in the fault matrix: answer lost after the booking "
        f"{twice('lost_response')}, request never arrived {twice('lost_request')}, booked late "
        f"within the promised delay {twice('late_within')}, booked later than promised "
        f"{twice(FAULT)}."
    )


def _ours(matrix: Matrix) -> str:
    within = matrix.column(System.OURS, "late_within")
    late = matrix.column(System.OURS, FAULT)
    return (
        "Our program keeps looking until the promised delay and a margin have passed, and never "
        "sends a second time by itself. When the ERP books within its promise, the program finds "
        f"the entry and asks nobody: posted once in {within.posted_once} of {within.runs} runs "
        "of that case. If the last look still finds nothing, it cannot tell a slow booking from a "
        "lost request, and a person has to read the closed ledger. With a booking later than "
        f"promised that happened in {late.unresolved} of {late.runs} runs. In {late.posted_once} "
        "the worker was also killed, and the last look came after the booking had appeared."
    )


def view(recording: Recording, matrix_file: Path = MATRIX) -> WalkthroughView:
    matrix = Matrix.model_validate_json(matrix_file.read_bytes())
    columns = tuple(
        WalkColumn(
            name=NAMES[run.system],
            ending=ending_of(run),
            steps=run.steps,
            ledger=run.ledger,
            verdict=_verdict(run),
            matrix=_tally(matrix, run.system),
        )
        for run in recording.runs
    )
    return WalkthroughView(
        intro=(
            "An ERP is the accounting program that keeps a company's ledger, the list of booked "
            "invoices. Here it receives one invoice, sends no answer, and books it "
            f"{recording.booked_after_s:g} seconds later, although it promises to take no more "
            f"than {recording.promised_s:g}. Both times are shortened for the test; the promise "
            "is 30 seconds in the real setting. This is the hardest case, because the ERP breaks "
            "its promise. When a booking arrives within the promise, Bon à payer finds it by "
            "itself."
        ),
        columns=columns,
        search=_search(matrix),
        ours=_ours(matrix),
        recorded=(
            f"Recorded on {recording.recorded_at:%Y-%m-%d} (UTC) with commit "
            f"{recording.commit[:7]}."
        ),
        counted=(
            f"Counts: reports/fault_matrix.json, run on {matrix.generated_at:%Y-%m-%d} with "
            f"commit {matrix.git_commit[:7]}."
        ),
    )


def load(path: Path = RECORDING) -> Recording:
    return Recording.model_validate_json(path.read_bytes())


def text(shown: WalkthroughView) -> str:
    """The three timelines and ledgers for a terminal."""
    lines = [shown.intro]
    for column in shown.columns:
        lines += ["", column.name, "-" * len(column.name)]
        for step in column.steps:
            often = f" ({step.times} times, until {step.until:g} s)" if step.times > 1 else ""
            who = "" if step.by_erp else "program: "
            lines.append(f"  {step.at:5.1f} s  {who}{step.text}{often}")
        lines.append("  Ledger after the day is closed:")
        lines += [
            f"    {e.number}  {e.invoice}  {e.total} {e.currency}" for e in column.ledger
        ] or ["    empty"]
        lines += [f"  {column.verdict}", f"  {column.matrix}"]
    lines += ["", shown.search, "", shown.ours, "", shown.recorded, shown.counted]
    return "\n".join(lines) + "\n"


def markdown(shown: WalkthroughView) -> str:
    """For the README."""
    lines = [
        "## The same lost answer, three programs",
        "",
        shown.intro,
        "",
        "| What the program does | In the ledger | What happened here | Full fault matrix |",
        "| --- | --- | --- | --- |",
    ]
    for column in shown.columns:
        lines.append(
            f"| {column.name} | {len(column.ledger)} | {column.verdict} | {column.matrix} |"
        )
    lines += [
        "",
        shown.search,
        "",
        shown.ours,
        "",
        f"Run it: `make walkthrough`. {shown.recorded} {shown.counted}",
    ]
    return "\n".join(lines) + "\n"


# --- recording ---------------------------------------------------------------------------------


_ROWS = TypeAdapter(list[dict[str, str | int | list[object]]])
_AUDIT = TypeAdapter(list[Audit])


async def _asked(dsn: str) -> tuple[float, str] | None:
    """When after the dispatch a person was asked, and why, by the clock of the database."""
    async with await AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT extract(epoch FROM asked.at - sent.at)::float8, asked.data->>'reason'"
            " FROM events asked JOIN events sent USING (workflow_id)"
            " WHERE asked.action = 'asked' AND sent.action = 'ready -> dispatched'"
            " ORDER BY asked.id DESC LIMIT 1"
        )
        row = await cursor.fetchone()
    return None if row is None else (float(row[0]), str(row[1]))


async def record() -> Recording:
    from bap.workflow.worker import connect
    from chaos import report
    from chaos.lane import Job, Lane
    from chaos.matrix import COMMIT_DELAY, Cell, Group, plan
    from chaos.settings import TEMPORAL

    source = report.source()
    cell = Cell(Group.SINGLE, CELL_ROW, FAULT)
    delay = plan(System.OURS, cell, 0).delay
    assert delay is not None
    client = await connect(TEMPORAL, identity="bap-walkthrough")
    runs: list[Run] = []
    with tempfile.TemporaryDirectory(prefix="bap-walkthrough-") as folder:
        async with Lane(Path(folder), client, Path(folder) / "evidence").running() as lane:
            for system in System:
                result = await lane.run(Job(system, cell, 0, 3))
                if result.stuck or not result.struck or result.note:
                    raise RuntimeError(f"{system}: the run says nothing: {result.note or result}")
                # The ERP is emptied at the start of the next run, not at the end of this one.
                answer = await lane.http.get("/admin/audit")
                audit = _AUDIT.validate_python(answer.raise_for_status().json()["EVENTS"])
                asked = await _asked(lane.dsn) if system is System.OURS else None
                ledger = tuple(
                    WalkEntry(
                        number=str(row["NO_ECR"]),
                        invoice=str(row["NO_FACT"]),
                        total=Decimal(str(row["MT_TTC"])),
                        currency=str(row["DEV"]),
                    )
                    for row in _ROWS.validate_python(result.facts["journal"])
                )
                runs.append(
                    Run(
                        system=system,
                        steps=steps_of(audit, asked),
                        ledger=ledger,
                        asked=asked[1] if asked else None,
                    )
                )
    dirty = source["uncommitted"]
    return Recording(
        commit=str(source["git_commit"]) + (" with uncommitted changes" if dirty else ""),
        recorded_at=datetime.now(UTC),
        promised_s=COMMIT_DELAY,
        booked_after_s=delay,
        runs=tuple(runs),
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.demo.walkthrough")
    parser.add_argument(
        "--record", action="store_true", help=f"also write {RECORDING} and {REPORT}"
    )
    args = parser.parse_args()
    recording = asyncio.run(record())
    shown = view(recording)
    print(text(shown), end="")
    if args.record:
        RECORDING.write_text(recording.model_dump_json(indent=1) + "\n")
        REPORT.write_text(markdown(shown))


if __name__ == "__main__":
    main()
