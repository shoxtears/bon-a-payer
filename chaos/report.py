"""Totals per cell and per system, with what is needed to read them."""

import json
import platform
import re
import statistics
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from pydantic import TypeAdapter

from bap.risk.bounds import upper
from chaos.judge import BAD, Breach, Outcome
from chaos.lane import ROOT, Job
from chaos.matrix import SYSTEMS, Group, cells, not_applicable
from chaos.runner import LANES_ALWAYS, MAX_LOAD, SOURCES, Line, Measured, bad, key_of, latest
from chaos.settings import BACKOFF, TIMING

_BREACHES = TypeAdapter(list[str])
LOOPS_NOTE = (
    "The naive loops run one job at a time and take a file as one job, so their clean rival and "
    "redelivery columns hold by construction."
)
NOTES = [
    "The bound is the exact one-sided 95% Clopper-Pearson bound for the duplicate rate over "
    "the runs in which the planned fault struck and every bad run, struck or not "
    "(bad_unstruck). A run counts as one if any of its invoices has two entries or a wrong or"
    " foreign one, or if the ledger breaks a rule no person approved. The cells and their "
    "repetitions are fixed by design: the runs are not a random sample of the faults of "
    "production, so the bound says nothing about their frequency. A hold in a rival, "
    "redelivery or cancel cell is taken as explained by the cell: there only a lost approval "
    "is detected, any other unfounded hold reads as held.",
    LOOPS_NOTE,
    "In the rival cells the first invoice is held at the point until the second has gone as far "
    "as it goes: the worst order of the two, which production meets far less often.",
    "422_after books the invoice and answers 422 with a code the ERP does not document. The "
    "plain loops use the project's ERP client, which takes only the documented code FRS_BLOQUE "
    "as a refusal, so they treat this answer as an unknown outcome: a loop that does not search "
    "sends again and books twice, one that searches first finds the entry. A loop that took "
    "every 422 as a refusal would give up and record a failure for an invoice that is in the "
    "ledger.",
]
# Not bad, and no planned fault leads there: each needs an explanation.
_LISTED = (*BAD, Outcome.DISCREPANT)
_DOUBLED = (Outcome.DUPLICATE, Outcome.WRONG_ENTRY)


def _git(*args: str) -> str:
    command = ["git", *args]
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout  # noqa: S603


def _images() -> list[str]:
    compose = (ROOT / "docker-compose.yml").read_text()
    return re.findall(r"image: ((?:postgres|temporalio/temporal):[^@\s]+)", compose)


def source() -> dict[str, object]:
    """The code a run is made with. Read before the run: others may commit while it runs."""
    dirty = _git("status", "--porcelain", "--", *SOURCES, "uv.lock")
    return {"git_commit": _git("rev-parse", "HEAD").strip(), "uncommitted": dirty.splitlines()}


def _wrong(run: Line) -> list[str]:
    """What is not clean about a run, apart from a fault that did not strike."""
    what = [str(run["outcome"])] if run["outcome"] in _LISTED else []
    what += _BREACHES.validate_python(run["breaches"])
    what += [f"rival_{run['rival']}"] if run["rival"] in _LISTED else []
    what += ["stuck"] if run["stuck"] else []
    what += [str(run["note"])] if run.get("note") else []
    return what


def _doubled(run: Line) -> bool:
    return run["outcome"] in _DOUBLED or run["rival"] in _DOUBLED or bool(run["breaches"])


def _counts(runs: Sequence[Line]) -> dict[str, object]:
    """Outcomes and breaches are counted over the runs in which the fault struck, and over every
    bad run: a double posting is one whether or not the planned fault struck.
    """
    counted = [r for r in runs if r["struck"] or bad(r)]
    struck = sum(bool(r["struck"]) for r in runs)
    counts: dict[str, object] = {"runs": len(runs), "struck": struck}
    counts["bad_unstruck"] = len(counted) - struck
    counts["clean"] = sum(not _wrong(r) for r in counted)
    for outcome in Outcome:
        counts[outcome.value] = sum(r["outcome"] == outcome for r in counted)
    for breach in Breach:
        counts[breach.value] = sum(
            breach in _BREACHES.validate_python(r["breaches"]) for r in counted
        )
    counts["rival_bad"] = sum(r["rival"] in BAD for r in counted)
    counts["doubled"] = sum(_doubled(r) for r in counted)
    counts["real_kills"] = sum(int(str(r["kills"])) for r in runs)
    counts["fault_not_reached"] = len(runs) - struck
    counts["stuck"] = sum(bool(r["stuck"]) for r in counted)
    times = [float(str(r["settle_s"])) for r in counted]
    counts["median_settle_s"] = round(statistics.median(times), 2) if times else None
    return counts


def _bad_runs(attempts: Sequence[Line]) -> list[dict[str, object]]:
    """Every result that is not clean, by cell, with what is wrong with it. A later result of
    the same job does not take an earlier one out.
    """
    found: list[dict[str, object]] = []
    for r in attempts:
        what = _wrong(r) + ([] if r["struck"] else ["fault_not_reached"])
        if what:
            found.append({"cell": r["cell"], "rep": r["rep"], "what": what})
    return sorted(found, key=lambda run: (str(run["cell"]), str(run["rep"])))


def _discarded(found: Sequence[Line]) -> dict[str, object]:
    """The attempts that gave no result, over all starts."""
    discarded = [line for line in found if line["kind"] == "discarded"]
    open_attempts: Counter[str] = Counter()
    for line in found:
        open_attempts[key_of(line)] += 1 if line["kind"] == "started" else -1
    interrupted = {key: n for key, n in open_attempts.items() if n > 0}
    return {
        "attempts": len(discarded),
        "errors": sum(bool(line["error"]) for line in discarded),
        "interrupted": sum(interrupted.values()),
        "interrupted_jobs": sorted(interrupted),
        "list": [{k: line[k] for k in ("job", "reason", "error")} for line in discarded],
    }


def build(
    found: Sequence[Line],
    wanted: Sequence[Job],
    reps: dict[Group, int],
    lanes: int,
    code: str,
    source: dict[str, object],
    measured: Measured,
) -> dict[str, object]:
    keys = {job.key for job in wanted}
    ours_only = [line for line in found if key_of(line) in keys]
    attempts = [line for line in ours_only if line["kind"] == "result"]
    records = list(latest(attempts).values())
    systems: dict[str, object] = {}
    for system in SYSTEMS:
        ours = [r for r in records if r["system"] == system]
        if not ours:
            continue
        rows: list[dict[str, object]] = []
        for cell in cells():
            row: dict[str, object] = {"cell": cell.id}
            reason = not_applicable(system, cell)
            of_cell = [r for r in ours if r["cell"] == cell.id]
            if reason:
                rows.append(row | {"not_applicable": reason})
            elif of_cell:
                rows.append(row | _counts(of_cell))
        counted = [r for r in ours if r["struck"] or bad(r)]
        doubled = sum(map(_doubled, counted))
        listed = _bad_runs([r for r in attempts if r["system"] == system])
        systems[system] = {
            "totals": _counts(ours)
            | {
                "by_group": {
                    group.value: _counts(
                        [r for r in ours if str(r["cell"]).startswith(f"{group}/")]
                    )
                    for group in Group
                },
                "duplicate_rate_upper_95": upper(doubled, len(counted), 0.95) if counted else None,
            },
            "not_clean": list(dict.fromkeys(str(run["cell"]) for run in listed)),
            "bad_runs": listed,
            "cells": rows,
        }
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        **source,
        "code_fingerprint": code,
        "command": "python -m chaos " + " ".join(sys.argv[1:]),
        "versions": {
            "python": platform.python_version(),
            "temporalio": version("temporalio"),
            "psycopg": version("psycopg"),
            "service_images": _images(),
            "platform": platform.platform(),
        },
        "settings": {
            "timing_s": TIMING.model_dump(),
            "loop_backoff_s": BACKOFF,
            "repetitions": {group.value: n for group, n in reps.items()},
            "lanes": lanes,
            "lanes_above_load": [LANES_ALWAYS, MAX_LOAD],
        },
        "measured": asdict(measured)
        | {"note": "of the last start; the discarded attempts are counted over all starts"},
        "discarded": _discarded(ours_only),
        "runs_wanted": len(wanted),
        "runs_done": len(records),
        "notes": NOTES,
        "systems": systems,
    }


def write(path: Path, body: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=1) + "\n")


def summary(body: dict[str, object]) -> str:
    systems = TypeAdapter(dict[str, dict[str, object]]).validate_python(body["systems"])
    lines = [f"{body['runs_done']} of {body['runs_wanted']} runs"]
    for name, system in systems.items():
        totals = TypeAdapter(dict[str, object]).validate_python(system["totals"])
        del totals["by_group"]
        lines.append(f"{name}: {json.dumps(totals)}")
        not_clean = TypeAdapter(list[str]).validate_python(system["not_clean"])
        lines.append(f"  not clean: {', '.join(not_clean) or 'none'}")
    discarded = TypeAdapter(dict[str, object]).validate_python(body["discarded"])
    del discarded["list"]
    lines.append(f"discarded attempts: {json.dumps(discarded)}")
    return "\n".join([*lines, LOOPS_NOTE])
