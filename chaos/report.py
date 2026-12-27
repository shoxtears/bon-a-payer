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
from chaos.judge import Breach, Outcome
from chaos.lane import ROOT, Job
from chaos.matrix import SYSTEMS, Group, cells, not_applicable
from chaos.runner import Measured
from chaos.settings import BACKOFF, TIMING

_BREACHES = TypeAdapter(list[str])
NOTE = (
    "The bound is the exact one-sided 95% Clopper-Pearson bound for the duplicate rate over the "
    "runs counted here. The cells and their repetitions are fixed by design: the runs are not a "
    "random sample of the faults of production, so the bound says nothing about their frequency."
)


def _git(*args: str) -> str:
    command = ["git", *args]
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout  # noqa: S603


def _images() -> list[str]:
    compose = (ROOT / "docker-compose.yml").read_text()
    return re.findall(r"image: ((?:postgres|temporalio/temporal):[^@\s]+)", compose)


def _counts(records: Sequence[dict[str, object]]) -> dict[str, object]:
    counts: dict[str, object] = {"runs": len(records)}
    for outcome in Outcome:
        counts[outcome.value] = sum(r["outcome"] == outcome for r in records)
    for breach in Breach:
        counts[breach.value] = sum(
            breach in _BREACHES.validate_python(r["breaches"]) for r in records
        )
    bad = (Outcome.DUPLICATE, Outcome.LOST, Outcome.INCONSISTENT)
    counts["rival_bad"] = sum(r["rival"] in bad for r in records)
    counts["real_kills"] = sum(int(str(r["kills"])) for r in records)
    counts["fault_not_reached"] = sum(not r["struck"] for r in records)
    counts["stuck"] = sum(bool(r["stuck"]) for r in records)
    times = [float(str(r["settle_s"])) for r in records]
    counts["median_settle_s"] = round(statistics.median(times), 2) if times else None
    return counts


def build(
    records: Sequence[dict[str, object]],
    wanted: Sequence[Job],
    reps: dict[Group, int],
    lanes: int,
    code: str,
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
        duplicates = sum(r["outcome"] == Outcome.DUPLICATE for r in ours)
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
            "cells": rows,
        }
    dirty = _git("status", "--porcelain", "--", "chaos", "src/bap/workflow", "src/bap/db",
                 "services", "src/bap/erp_client.py", "src/bap/contracts.py")  # fmt: skip
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": _git("rev-parse", "HEAD").strip(),
        "uncommitted_changes": dirty.splitlines(),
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
        },
        "measured": asdict(measured)
        | {"note": "seconds and errors are those of the last start; a resumed run adds up"},
        "runs_wanted": len(wanted),
        "runs_done": len(records),
        "note": NOTE,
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
    return "\n".join(lines)
