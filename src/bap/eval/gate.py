"""``python -m bap.eval.gate``: compute the confirmatory numbers again from the committed rows
and compare every one with ``reports/*.json``. No model, no key, no services.

It covers the certificates, H1, H2, H3, the problem pack, the shift sets and H7. A report that
does not exist yet is named as not run.
"""

import argparse
import math
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache
from pathlib import Path

from pydantic import JsonValue

from bap.eval import confirm, freeze, orders, readings, results
from bap.eval.results import InvoiceRow

type Rows = Callable[[str], list[InvoiceRow]]

ORDER_FILES = ("calibration", "test", "test_true")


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
            fresh = confirm.calibration(old.run, rows("dev"), rows("calibration"))
            # what the certificates were made for is a fact about the code, not about the rows
            skip = {"release", "reissued"}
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


OF_ROWS = ("calibration", "h1", "h2", "h3", "problems", "shifts")


def check(area: results.Area, root: Path = Path()) -> Checked:

    @cache
    def rows(name: str) -> list[InvoiceRow]:
        return confirm.load(area, name)

    checked = Checked()
    for name in (*OF_ROWS, "h7"):
        if not (area.reports / f"{name}.json").exists():
            checked.not_run.append(name)
            continue
        try:
            found = _order_search(area, root) if name == "h7" else _of_rows(area, name, rows, root)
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
    parser.add_argument("--rehearsal", action="store_true", help="on the halves of dev")
    args = parser.parse_args(argv)
    area = results.REHEARSAL if args.rehearsal else results.CONFIRMATORY
    checked = check(area)
    print(f"computed again from the rows and equal: {', '.join(checked.same) or 'none'}")
    print(f"not run: {', '.join(checked.not_run) or 'none'}")
    if checked.differences:
        shown = "\n".join(checked.differences[:30])
        parser.exit(1, f"{len(checked.differences)} differences:\n{shown}\n")


if __name__ == "__main__":
    main()
