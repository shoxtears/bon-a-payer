"""``python -m bap.eval.gate``: compute the confirmatory numbers again from the committed rows
and compare every one with ``reports/*.json``. No model, no key, no services.

Version 1 is computed by its own frozen source (``bap.eval.v1``), so that no later change of the
checks or thresholds can touch it. Version 2, in ``reports/v2``, is computed by the code here:
H8, its certificate, the unusual wording and the comparison of the versions.

For version 1 it covers the certificates, H1 to H4, H6, H7, the problem pack, the shift sets
and the drift alarm. The runs of the fault matrix (H5) are not committed, so there only the
totals are compared with the cells. A report that does not exist yet is named as not run.
"""

import argparse
import math
import statistics
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache
from pathlib import Path

from pydantic import BaseModel, JsonValue, TypeAdapter

from bap.contracts import FileFormat
from bap.eval import confirm, corpus, data, freeze, orders, readings, redteam, results, v1
from bap.eval import open as access
from bap.eval.results import InvoiceRow
from bap.risk.bounds import upper

type Rows = Callable[[str], list[InvoiceRow]]

ORDER_FILES = ("calibration", "test", "test_true")
_COUNT = TypeAdapter(int)
_GROUPS = TypeAdapter(dict[str, dict[str, JsonValue]])


@dataclass
class Checked:
    same: list[str] = field(default_factory=list[str])
    not_run: list[str] = field(default_factory=list[str])
    differences: list[str] = field(default_factory=list[str])


def differences(stored: JsonValue, fresh: JsonValue, at: str) -> list[str]:
    """Where two dumped reports differ. Floats may differ in their last digits, because another
    machine adds them up in another order.
    """
    if isinstance(stored, dict) and isinstance(fresh, dict):
        keys = dict.fromkeys((*stored, *fresh))
        return [
            d for k in keys for d in differences(stored.get(k), fresh.get(k), f"{at}.{k}")
        ]  # fmt: skip
    if isinstance(stored, list) and isinstance(fresh, list) and len(stored) == len(fresh):
        return [
            d
            for i, (a, b) in enumerate(zip(stored, fresh, strict=True))
            for d in differences(a, b, f"{at}.{i}")
        ]
    if isinstance(stored, float) and isinstance(fresh, float):
        same = math.isclose(stored, fresh, rel_tol=1e-9, abs_tol=1e-12)
    else:
        same = stored == fresh
    return [] if same else [f"{at}: the report says {stored!r}, the rows give {fresh!r}"]


def _header(
    stored: results.Run,
    at: str,
    sets: Sequence[results.SetInfo],
    cost: Decimal,
    latencies: Sequence[float],
) -> list[str]:
    """The numbers of the header that come from the rows."""
    fresh = stored.model_copy(
        update={
            "sets": tuple(sets),
            "cost_usd": cost,
            "latency_s": statistics.median(latencies) if latencies else None,
        }
    )
    return differences(stored.model_dump(mode="json"), fresh.model_dump(mode="json"), f"{at}.run")


def _compare(stored: results.Report, fresh: results.Report, at: str, skip: set[str]) -> list[str]:
    left = skip | {"run"}
    return differences(
        stored.model_dump(mode="json", exclude=left),
        fresh.model_dump(mode="json", exclude=left),
        at,
    )


def _read[T: results.Report](area: results.Area, name: str, model: type[T]) -> T:
    return model.model_validate_json((area.reports / f"{name}.json").read_bytes())


def _of_rows(area: results.Area, name: str, rows: Rows, root: Path) -> list[str]:
    """One analysis of ``confirm`` over invoice rows."""

    def certified() -> Sequence[confirm.Certificate]:
        return _read(area, "calibration", confirm.Calibration).certificates

    used: tuple[str, ...]
    skip: set[str] = set()
    stored: results.Report
    fresh: results.Report
    match name:
        case "calibration":
            used = ("calibration", "dev")
            stored = old = _read(area, name, confirm.Calibration)
            fresh = confirm.calibration(old.run, rows("dev"), rows("calibration"), old.evidence)
            # what the certificates were made for is a fact about the code, not about the rows
            skip = {"release", "reissued"}
        case "h8":
            used = ("unseen-kinds",)
            stored = _read(area, name, confirm.H8)
            fresh = confirm.h8(stored.run, rows("unseen-kinds"), certified())
        case "unusual":
            used = ("unusual-wording",)
            stored = _read(area, name, confirm.Unusual)
            fresh = confirm.unusual(stored.run, rows("unusual-wording"), certified())
        case "versions":
            used = tuple(confirm.COMPARED)
            stored = _read(area, name, confirm.Versions)
            old_rows = {n: confirm.load_v1(area, n) for n in used}
            first = _read(results.CONFIRMATORY, "calibration", confirm.Calibration).certificates
            new_rows = {n: rows(n) for n in used}
            fresh = confirm.versions(stored.run, old_rows, new_rows, first, certified())
        case "h1":
            used = ("test",)
            stored = _read(area, name, confirm.H1)
            fresh = confirm.h1(stored.run, rows("test"), certified())
        case "h2":
            used = ("test", "dev")
            stored = _read(area, name, confirm.H2)
            fresh = confirm.h2(stored.run, rows("dev"), rows("test"), certified())
        case "h3":
            used = ("calibration", "test")
            stored = _read(area, name, confirm.H3)
            fresh = confirm.h3(stored.run, [*rows("calibration"), *rows("test")])
        case "problems":
            used = ("problems", "test")
            stored = _read(area, name, confirm.Problems)
            fresh = confirm.problems(stored.run, rows("problems"), rows("test"), certified())
        case "drift":
            used = ("calibration", "test", *confirm.SHIFT_SETS)
            stored = _read(area, name, confirm.Drift)
            judged = {n: rows(n) for n in used[1:]}
            fresh = confirm.drift_alarms(stored.run, rows("calibration"), judged)
        case _:
            used = confirm.SHIFT_SETS
            stored = _read(area, name, confirm.Shifts)
            fresh = confirm.shifts(stored.run, {n: rows(n) for n in used}, certified())
    every = [row for n in used for row in rows(n)]
    sets = [readings.set_info(n, area, [r.status for r in rows(n)], root) for n in used]
    cost = sum((r.cost for r in every), Decimal(0))
    latencies = [r.latency for r in every if r.latency is not None]
    return _compare(stored, fresh, name, skip) + _header(stored.run, name, sets, cost, latencies)


def _order_search(area: results.Area, root: Path) -> list[str]:
    found: list[str] = []
    files: dict[str, orders.Results] = {}
    for name in ORDER_FILES:
        at = f"order_search_{name}"
        files[name] = orders.Results.model_validate_json((area.reports / f"{at}.json").read_bytes())
        methods = dict.fromkeys(r.method for r in files[name].rows)
        fresh = {
            m: orders.summarise([r for r in files[name].rows if r.method == m]) for m in methods
        }
        found += differences(
            {m: {k: s.model_dump(mode="json") for k, s in v.items()}
             for m, v in files[name].summaries.items()},
            {m: {k: s.model_dump(mode="json") for k, s in v.items()} for m, v in fresh.items()},
            f"{at}.summaries",
        )  # fmt: skip
    stored = _read(area, "h7", confirm.H7)
    fresh_h7 = confirm.h7(stored.run, *(files[name].rows for name in ORDER_FILES))
    every = [r for name in ORDER_FILES for r in files[name].rows]
    sets = [
        readings.set_info(
            f"orders-{name}",
            area,
            [r.method for r in files[name].rows if r.method == "set_search"],
            root,
        )
        for name in ("calibration", "test")
    ]
    cost = sum((r.cost for r in every), Decimal(0))
    latencies = [r.latency for r in every if r.method == "agent"]
    return (
        found
        + _compare(stored, fresh_h7, "h7", set())
        + _header(stored.run, "h7", sets, cost, latencies)
    )


def _corpus(area: results.Area, root: Path) -> list[str]:
    stored = _read(area, "h4", corpus.H4)
    found = results.read_rows(area.runs / f"{data.CORPUS}.jsonl.gz", corpus.CorpusRow)
    certified = _read(area, "calibration", confirm.Calibration).certificates
    fresh = corpus.h4(stored.run, found, certified)
    opened = [] if area.rehearsal else access.openings(data.CORPUS, root, area.version)
    # the corpus holds no invoices of ours, so ``set_info`` cannot describe it
    info = results.SetInfo(
        name=f"dev, stand-in for {data.CORPUS}" if area.rehearsal else data.CORPUS,
        sha256=data.sha256("\n".join(row.sha256 for row in found).encode()),
        history_sha256="",
        invoices=len(found),
        openings=len(opened),
        again=tuple(o.again for o in opened if o.again),
        statuses=dict(Counter(row.status or "not scored" for row in found)),
    )
    cost = sum((row.cost for row in found), Decimal(0))
    latencies = [row.latency for row in found if row.latency is not None]
    return _compare(stored, fresh, "h4", set()) + _header(stored.run, "h4", [info], cost, latencies)


def _red_team(area: results.Area, root: Path) -> list[str]:
    stored = _read(area, "h6", confirm.H6)
    found = results.read_rows(area.runs / "redteam.jsonl.gz", redteam.Result)
    certified = _read(area, "calibration", confirm.Calibration).certificates
    fresh = confirm.h6(stored.run, found, certified)
    statuses = ["xml_only" if r.file_format is FileFormat.UBL else "ok" for r in found]
    info = readings.set_info("redteam", area, statuses, root)
    cost = sum((r.cost for r in found), Decimal(0))
    latencies = [t for r in found for t in r.latencies]
    return _compare(stored, fresh, "h6", set()) + _header(stored.run, "h6", [info], cost, latencies)


class _System(BaseModel):
    totals: dict[str, JsonValue]
    cells: list[dict[str, JsonValue]]


class _Matrix(BaseModel):
    systems: dict[str, _System]


# Not sums of the cells: the groups are compared one by one, the others are a median and a bound.
_NOT_SUMMED = ("by_group", "median_settle_s", "duplicate_rate_upper_95")


def _fault_matrix(area: results.Area) -> list[str] | None:
    """None for a file of the older form, which does not count what the totals are made of."""
    matrix = _Matrix.model_validate_json((area.reports / "fault_matrix.json").read_bytes())
    if any("bad_unstruck" not in s.totals for s in matrix.systems.values()):
        return None
    found: list[str] = []
    for name, system in matrix.systems.items():
        at = f"fault_matrix.{name}"
        ran = [c for c in system.cells if "not_applicable" not in c]
        groups = _GROUPS.validate_python(system.totals.get("by_group", {}))
        for group, totals in (("", system.totals), *groups.items()):
            cells = [c for c in ran if str(c["cell"]).startswith(f"{group}/" if group else "")]
            for key, total in totals.items():
                if key in _NOT_SUMMED:
                    continue
                summed = sum(_COUNT.validate_python(c.get(key, 0)) for c in cells)
                if total != summed:
                    where = f"{at}.{group}.{key}" if group else f"{at}.{key}"
                    found.append(f"{where}: the report says {total!r}, the cells give {summed}")
        struck, unstruck, doubled = (
            _COUNT.validate_python(system.totals.get(key))
            for key in ("struck", "bad_unstruck", "doubled")
        )
        bound = upper(doubled, struck + unstruck) if struck + unstruck else None
        found += differences(
            system.totals.get("duplicate_rate_upper_95"), bound, f"{at}.duplicate_rate_upper_95"
        )
    return found


OF_ROWS = ("calibration", "h1", "h2", "h3", "problems", "shifts", "drift")
ANALYSES = (*OF_ROWS, "h4", "fault_matrix", "h6", "h7")


def check(area: results.Area, root: Path = Path()) -> Checked:

    @cache
    def rows(name: str) -> list[InvoiceRow]:
        return confirm.load(area, name)

    checked = Checked()
    for name in confirm.ANALYSES_V2 if area.version == 2 else ANALYSES:
        if not (area.reports / f"{name}.json").exists():
            checked.not_run.append(name)
            continue
        try:
            match name:
                case "h4":
                    found = _corpus(area, root)
                case "h6":
                    found = _red_team(area, root)
                case "h7":
                    found = _order_search(area, root)
                case "fault_matrix":
                    summed = _fault_matrix(area)
                    if summed is None:
                        checked.not_run.append("fault_matrix (a file of the older form)")
                        continue
                    found = summed
                case _:
                    found = _of_rows(area, name, rows, root)
        except FileNotFoundError as absent:
            found = [f"{name}: {absent.filename} is missing"]
        except (ValueError, freeze.Refused) as unreadable:
            found = [f"{name}: {unreadable}"]
        checked.differences += found
        if not found:
            checked.same.append(name)
    return checked


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval.gate")
    parser.add_argument("--rehearsal", action="store_true", help="version 2 on the halves of dev")
    args = parser.parse_args(argv)
    failed = False
    if not args.rehearsal:
        print("version 1, computed by its frozen source:", flush=True)
        try:
            failed = v1.gate(Path()) != 0
        except freeze.Refused as refused:
            parser.exit(1, f"{refused}\n")
    print("version 2:")
    checked = check(results.area_of(2, args.rehearsal))
    print(f"computed again from the rows and equal: {', '.join(checked.same) or 'none'}")
    print(f"not run: {', '.join(checked.not_run) or 'none'}")
    if checked.differences:
        shown = "\n".join(checked.differences[:30])
        parser.exit(1, f"{len(checked.differences)} differences:\n{shown}\n")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
