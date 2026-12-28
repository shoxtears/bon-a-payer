"""What the confirmatory runs write: the per-item rows and the header of every report file.

``runs/<set>.jsonl.gz`` holds one ``InvoiceRow`` per invoice; ``reports/<name>.json`` holds one
``Report``. The models of the single reports stand in ``bap.eval.confirm``.
"""

import gzip
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from pydantic import JsonValue

from bap.contracts import CheckResult, FileFormat, Model, PostingRequest
from bap.eval.baselines import Answered
from bap.eval.judge import Scored
from bap.workflow.models import Values


@dataclass(frozen=True)
class Area:
    """Where one kind of run reads and writes."""

    reports: Path
    runs: Path
    rehearsal: bool
    version: int = 1


# version 1, which is finished
CONFIRMATORY = Area(Path("reports"), Path("runs"), rehearsal=False)
REHEARSAL = Area(Path("var/rehearsal/reports"), Path("var/rehearsal/runs"), rehearsal=True)
CONFIRMATORY_V2 = Area(Path("reports/v2"), Path("runs/v2"), rehearsal=False, version=2)
REHEARSAL_V2 = Area(
    Path("var/rehearsal/v2/reports"), Path("var/rehearsal/v2/runs"), rehearsal=True, version=2
)


def area_of(version: int, rehearsal: bool) -> Area:
    if version == 2:
        return REHEARSAL_V2 if rehearsal else CONFIRMATORY_V2
    return REHEARSAL if rehearsal else CONFIRMATORY


def v1_rows(area: Area, name: str) -> Path:
    """Where the rows stand with which version 1 judged a set of version 2. Test and the old
    held-out set are those of its own runs.
    """
    if not area.rehearsal and name in ("test", "shift-heldout"):
        return CONFIRMATORY.runs / f"{name}.jsonl.gz"
    return area.runs.parent / "v1" / f"{name}.jsonl.gz"


class ErrorSeen(Model):
    """A field of the page that was read wrongly, and whether the verifier disputed it."""

    outcome: str
    caught: bool


class InvoiceRow(Model):
    """One invoice of a set as the system judged it, next to the truth."""

    history_id: str
    seed: int
    position: int
    file_format: FileFormat
    layout: str | None
    tags: tuple[str, ...]
    supplier_id: str
    """The true supplier: the cluster of the bootstrap."""
    gross: Decimal | None
    """The true total, for euros at risk."""
    status: str
    """Of the page reading: ``ok``, ``xml_only``, ``unreadable`` or why the call failed."""
    checks: tuple[CheckResult, ...]
    """With the order search."""
    scored: Scored
    broken_rules: tuple[str, ...]
    differing: tuple[str, ...]
    posted_orders: tuple[str, ...]
    true_orders: tuple[str, ...]
    header: Values | None = None
    """The values that would be posted."""
    request: PostingRequest | None = None
    unbooked: tuple[str, ...] = ()
    """What ``not_booked`` reports; such an invoice is held at every threshold."""
    link: str | None
    errors: dict[str, ErrorSeen]
    """By field path, for invoices with a page."""
    flags: dict[str, str]
    """What the verifier disputed or did not find, by field path."""
    swaps: dict[str, bool]
    """Mistakes made on purpose in a right reading, and whether each was caught."""
    values: JsonValue
    """What was read, without the evidence."""
    opinion: Answered | None = None
    cost: Decimal
    """USD of the calls made for this invoice."""
    latency: float | None
    """Seconds. None for an answer from a batch."""


class SetInfo(Model):
    name: str
    sha256: str
    """Of the manifest: the files."""
    history_sha256: str
    invoices: int
    openings: int
    again: tuple[str, ...] = ()
    """The reason of every opening after the first."""
    statuses: dict[str, int]
    """Invoices by the outcome of their page reading."""


class Run(Model):
    written: datetime
    git_commit: str
    dirty: bool
    frozen_commit: str | None
    models: dict[str, str]
    prompt_sha256: dict[str, str]
    seed: int
    """Of ties, resamples and random orders."""
    cost_usd: Decimal
    latency_s: float | None
    """Median of the single calls; batches have none."""
    sets: tuple[SetInfo, ...]
    rehearsal: bool
    """True for dev: not evidence."""


class Report(Model):
    run: Run


def write_rows(path: Path, rows: Sequence[Model]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".part")
    # no timestamp in the header: the same rows give the same file
    with temporary.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as out:
        for row in rows:
            out.write(row.model_dump_json().encode() + b"\n")
    temporary.replace(path)


def read_rows[T: Model](path: Path, model: type[T]) -> list[T]:
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        return [model.model_validate_json(line) for line in lines]


def write_report(area: Area, name: str, report: Report) -> Path:
    path = area.reports / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report.model_dump_json(indent=1) + "\n")
    return path
