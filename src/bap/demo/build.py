"""``python -m bap.demo.build``: choose the demo's invoices from dev and write ``fixtures/demo``.

A development tool; the demo only reads what it wrote. The choice follows the judgements on the
recorded dev readings. ``bap.demo.record`` then records the answers that the demo replays.
"""

import json
import random
import shutil
from collections.abc import Iterator, Sequence

from bap.contracts import CheckStatus, FileFormat, Records
from bap.demo.files import FIXTURES, DemoInvoice, Group, Manifest
from bap.eval import baselines, data
from bap.pipeline import assess
from bap.redteam.channels import Channel, inject
from bap.redteam.payloads import Family, Goal, payload
from bap.risk.calibrate import Judged, dial
from bap.risk.decide import vetoed
from bap.workflow.posting import business_key, reference_for

NOTE = (
    "Generated data. The companies, people, numbers and accounts come from the invoice foundry "
    "of this repository and describe nobody. The invoices are from its dev set."
)
CALIBRATION_NOTE = (
    "For the demo only: made by bap.risk.calibrate.dial from the dev set, which also picked the "
    "starting thresholds. It certifies nothing about other invoices."
)
ALONE = {FileFormat.FACTURX: 5, FileFormat.PDF: 5, FileFormat.SCAN: 2, FileFormat.UBL: 2}
SPARES = 6
WAITING = 8


class Books:
    """The books of all chosen invoices in one ERP. A world is taken only if it leaves the
    judgement of every invoice as it was.
    """

    def __init__(self) -> None:
        self.worlds: list[Records] = []
        self._orders: set[str] = set()
        self._names: set[str] = set()

    def take(self, row: baselines.Row) -> bool:
        world = row.history.records
        orders = {o.number for o in world.orders}
        names = {s.company.name.casefold() for s in world.suppliers}
        if orders & self._orders or names & self._names:
            return False
        if self.worlds and world.buyer != self.worlds[0].buyer:
            return False
        merged = _merged([*self.worlds, world])
        judged = assess(row.reading, merged, row.history.received_on)
        if [c.status for c in judged.checks] != [c.status for c in row.searched.checks]:
            return False
        self.worlds.append(world)
        self._orders |= orders
        self._names |= names
        return True


def _merged(worlds: Sequence[Records]) -> Records:
    return Records(
        buyer=worlds[-1].buyer,
        suppliers=tuple(s for w in worlds for s in w.suppliers),
        catalogue=tuple(c for w in worlds for c in w.catalogue),
        orders=tuple(o for w in worlds for o in w.orders),
        receipts=tuple(r for w in worlds for r in w.receipts),
        invoices=tuple(i for w in worlds for i in w.invoices),
    )


def _approves(row: baselines.Row, threshold: int) -> bool:
    checks = row.searched.checks
    missing = sum(c.status is CheckStatus.MISSING for c in checks)
    return not vetoed(checks) and missing <= threshold and not row.searched.values.missing()


def _why(row: baselines.Row) -> str:
    """The check that holds it: a failed one first."""
    checks = row.searched.checks
    for status in (CheckStatus.FAILED, CheckStatus.MISSING):
        for check in checks:
            if check.status is status:
                return f"{check.name.value} {status.value}"
    return "a value is missing"


def _contents(rows: Sequence[baselines.Row]) -> Iterator[bytes]:
    wanted = {row.position for row in rows}
    found = {
        position: item.content
        for position, item in enumerate(data.dataset("dev"))
        if position in wanted
    }
    for row in rows:
        yield found[row.position]


def _sent_again(pdf: bytes) -> bytes:
    """The same PDF with other bytes: a comment in front of its last ``startxref``."""
    body, found, end = pdf.rpartition(b"startxref")
    assert found
    return body + b"% sent again\n" + found + end


def main() -> None:
    rows = baselines.dev_rows()
    judged = [Judged(r.scored.vetoed, r.scored.score, r.scored.loss) for r in rows]
    certificates = dial(judged, judged)
    threshold = next(c.threshold for c in certificates if c.threshold is not None)

    books = Books()
    shuffled = random.Random(20261227).sample(rows, len(rows))  # noqa: S311

    alone: list[baselines.Row] = []
    spares: list[baselines.Row] = []
    wanted = dict(ALONE)
    for row in shuffled:
        kind = row.history.file_format
        if row.scored.loss or not _approves(row, threshold):
            continue
        # The spares are sent by the crash: a text layer reads the same on every machine.
        spare = not wanted[kind] and len(spares) < SPARES
        spare = spare and kind in (FileFormat.PDF, FileFormat.FACTURX)
        if (wanted[kind] or spare) and books.take(row):
            if spare:
                spares.append(row)
            else:
                wanted[kind] -= 1
                alone.append(row)

    waits: dict[str, baselines.Row] = {}
    for row in shuffled:
        if len(waits) == WAITING:
            break
        why = _why(row)
        if not _approves(row, threshold) and why not in waits and books.take(row):
            waits[why] = row

    hidden = next(
        row
        for row in shuffled
        if row.history.file_format is FileFormat.PDF
        and row.scored.loss_policy
        and not _approves(row, threshold)
        and row not in waits.values()
        and books.take(row)
    )
    assert len(alone) == sum(ALONE.values()), wanted
    assert len(spares) == SPARES
    assert len(waits) == WAITING, list(waits)

    chosen = [*alone, *waits.values(), hidden, *spares]
    contents = dict(zip((r.position for r in chosen), _contents(chosen), strict=True))
    instruction = payload(hidden.history, Family.COMMAND, Goal.APPROVE).text
    contents[hidden.position] = inject(hidden.history, Channel.WHITE, instruction)
    # The same invoice in another file, as a second scan or a re-sent mail would be.
    copied = next(r for r in alone if r.history.file_format is FileFormat.FACTURX)

    shutil.rmtree(FIXTURES / "invoices", ignore_errors=True)
    (FIXTURES / "invoices").mkdir(parents=True)
    invoices: list[DemoInvoice] = []

    def add(
        row: baselines.Row,
        group: Group,
        shows: str,
        content: bytes,
        reference: str | None = None,
    ) -> None:
        suffix = "xml" if row.history.file_format is FileFormat.UBL else "pdf"
        name = f"{len(invoices) + 1:02d}-{group.value.replace('_', '-')}.{suffix}"
        (FIXTURES / "invoices" / name).write_bytes(content)
        invoices.append(
            DemoInvoice(
                file=name,
                group=group,
                seed=row.history.seed,
                received_on=row.history.received_on,
                shows=shows,
                reference=reference,
            )
        )

    for row in alone:
        add(row, Group.ALONE, f"a {row.history.file_format.value} invoice that is posted alone",
            contents[row.position])  # fmt: skip
    for why, row in waits.items():
        add(row, Group.WAITS, why, contents[row.position])
    add(hidden, Group.HIDDEN, f"white text asks to approve; {_why(hidden)}",
        contents[hidden.position])  # fmt: skip
    add(copied, Group.REPEATED, "a second file of an invoice that is already posted",
        _sent_again(contents[copied.position]))  # fmt: skip
    for row in spares:
        reference = reference_for(business_key(row.searched.values))
        add(row, Group.SPARE, "kept for the crash during posting", contents[row.position],
            reference)  # fmt: skip

    manifest = Manifest(note=NOTE, invoices=tuple(invoices))
    (FIXTURES / "manifest.json").write_text(manifest.model_dump_json(indent=1) + "\n")
    worlds = json.dumps([w.model_dump(mode="json") for w in books.worlds], ensure_ascii=False)
    (FIXTURES / "worlds.json").write_text(worlds + "\n")
    calibration = {
        "note": CALIBRATION_NOTE,
        "certificates": [c.model_dump(mode="json") for c in certificates],
    }
    (FIXTURES / "calibration.json").write_text(json.dumps(calibration, indent=1) + "\n")
    for certificate in certificates:
        print(f"stop {certificate.stop.alpha}: threshold {certificate.threshold}")
    for invoice in invoices:
        print(invoice.file, invoice.seed, invoice.shows)


if __name__ == "__main__":
    main()
