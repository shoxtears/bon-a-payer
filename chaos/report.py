"""Totals per cell and per system, with what is needed to read them."""

import json
import platform
import re
import statistics
import subprocess
import sys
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
from chaos.runner import LANES_ALWAYS, MAX_LOAD, Measured
from chaos.settings import BACKOFF, TIMING

_BREACHES = TypeAdapter(list[str])
LOOPS_NOTE = (
    "The naive loops run one job at a time, so their clean rival column holds by construction."
)
NOTES = [
    "The bound is the exact one-sided 95% Clopper-Pearson bound for the duplicate rate over the "
    "runs counted here; a run with a wrong or foreign ledger entry counts as one. The cells and "
    "their repetitions are fixed by design: the runs are not a random sample of the faults of "
    "production, so the bound says nothing about their frequency.",
    LOOPS_NOTE,
    "In the rival cells the first invoice is held at the point until the second has gone as far "
    "as it goes: the worst order of the two, which production meets far less often.",
    "422_after books the invoice and answers 422 with a code the ERP does not document. Both "
    "loops use the project's ERP client, which takes only the documented code FRS_BLOQUE as a "
    "refusal, so they treat this answer as an unknown outcome: the plain loop sends again and "
    "books twice, the other searches first and finds the entry. A loop that took every 422 as "
    "a refusal would give up and record a failure for an invoice that is in the ledger.",
]
NOT_CLEAN = (*BAD, *Breach, "rival_bad", "stuck")


def _git(*args: str) -> str:
    command = ["git", *args]
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout  # noqa: S603


def _images() -> list[str]:
    compose = (ROOT / "docker-compose.yml").read_text()
    return re.findall(r"image: ((?:postgres|temporalio/temporal):[^@\s]+)", compose)


def source() -> dict[str, object]:
    """The code a run is made with. Read before the run: others may commit while it runs."""
    dirty = _git("status", "--porcelain", "--", "chaos", "src/bap/workflow", "src/bap/db",
                 "services", "src/bap/erp_client.py", "src/bap/contracts.py")  # fmt: skip
    return {"git_commit": _git("rev-parse", "HEAD").strip(), "uncommitted": dirty.splitlines()}


def _counts(records: Sequence[dict[str, object]]) -> dict[str, object]:
    counts: dict[str, object] = {"runs": len(records)}
    for outcome in Outcome:
        counts[outcome.value] = sum(r["outcome"] == outcome for r in records)
    for breach in Breach:
        counts[breach.value] = sum(
            breach in _BREACHES.validate_python(r["breaches"]) for r in records
        )
    counts["rival_bad"] = sum(r["rival"] in BAD for r in records)
    counts["real_kills"] = sum(int(str(r["kills"])) for r in records)
    counts["fault_not_reached"] = sum(not r["struck"] for r in records)
    counts["stuck"] = sum(bool(r["stuck"]) for r in records)
    times = [float(str(r["settle_s"])) for r in records]
    counts["median_settle_s"] = round(statistics.median(times), 2) if times else None
    return counts


def _bad_runs(records: Sequence[dict[str, object]]) -> list[dict[str, object]]:
    """Every run that is not clean, by cell, with what is wrong with it."""
    found: list[dict[str, object]] = []
    for r in records:
        what = [str(r["outcome"])] if r["outcome"] in BAD else []
        what += _BREACHES.validate_python(r["breaches"])
        what += [f"rival_{r['rival']}"] if r["rival"] in BAD else []
        what += ["stuck"] if r["stuck"] else []
        what += [] if r["struck"] else ["fault_not_reached"]
        if what:
            found.append({"cell": r["cell"], "rep": r["rep"], "what": what})
    return sorted(found, key=lambda run: (str(run["cell"]), str(run["rep"])))


def build(
    records: Sequence[dict[str, object]],
    wanted: Sequence[Job],
    reps: dict[Group, int],
    lanes: int,
    code: str,
    source: dict[str, object],
    measured: Measured,
) -> dict[str, object]:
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
        doubled = (Outcome.DUPLICATE, Outcome.WRONG_ENTRY)
        duplicates = sum(r["outcome"] in doubled for r in ours)
        systems[system] = {
            "totals": _counts(ours)
            | {
                "by_group": {
                    group.value: _counts(
                        [r for r in ours if str(r["cell"]).startswith(f"{group}/")]
                    )
                    for group in Group
                },
                "duplicate_rate_upper_95": upper(duplicates, len(ours), 0.95),
            },
            "not_clean": [
                row["cell"]
                for row in rows
                if any(row.get(key) for key in (*NOT_CLEAN, "fault_not_reached"))
            ],
            "bad_runs": _bad_runs(ours),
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
        | {"note": "seconds and errors are those of the last start; a resumed run adds up"},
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
    return "\n".join([*lines, LOOPS_NOTE])
