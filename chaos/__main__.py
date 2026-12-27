"""``python -m chaos run --out reports/fault_matrix.json``; ``--cells`` runs a part."""

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
import time
from collections.abc import Generator
from pathlib import Path

from chaos import report, runner
from chaos.lane import ROOT
from chaos.matrix import SYSTEMS, Group

LOCK = Path.home() / "Developer/Dev/portfolio-plans/heavy.lock"
OWNER = "bon-a-payer"


@contextlib.contextmanager
def heavy_lock(wait: float = 60.0) -> Generator[None]:
    """The machine's lock for heavy work, shared with other projects. Never takes another's."""
    while True:
        try:
            LOCK.mkdir()
            break
        except FileExistsError:
            logging.info("the heavy lock is taken; waiting")
            time.sleep(wait)
    try:
        (LOCK / "owner").write_text(OWNER)
        yield
    finally:
        (LOCK / "owner").unlink(missing_ok=True)
        LOCK.rmdir()


def _stop(*_: object) -> None:
    raise KeyboardInterrupt


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m chaos")
    command = parser.add_subparsers(dest="command", required=True).add_parser("run")
    command.add_argument("--out", type=Path, default=ROOT / "reports/fault_matrix.json")
    command.add_argument("--cells", default="", help="comma-separated globs over cell ids")
    command.add_argument("--systems", default=",".join(SYSTEMS))
    command.add_argument("--lanes", type=int, default=8)
    command.add_argument(
        "--singles", type=int, default=4, help="repetitions of a single or cancel cell"
    )
    command.add_argument("--pairs", type=int, default=6, help="repetitions of a pair cell")
    command.add_argument("--results", type=Path, default=ROOT / "var/chaos/runs.jsonl")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    signal.signal(signal.SIGTERM, _stop)

    reps = {Group.SINGLE: args.singles, Group.PAIR: args.pairs, Group.CANCEL: args.singles}
    patterns = [p for p in args.cells.split(",") if p]
    systems = [s.strip() for s in args.systems.split(",")]
    wanted = runner.jobs(reps, patterns, systems)
    code = runner.fingerprint()
    source = report.source()
    todo = [job for job in wanted if job.key not in runner.finished(args.results, code)]
    logging.info("%d runs wanted, %d to do", len(wanted), len(todo))
    # A part is light enough to run beside others; the whole matrix takes the machine.
    whole = not patterns and set(systems) == set(SYSTEMS)
    with heavy_lock() if whole else contextlib.nullcontext():
        measured = asyncio.run(runner.run(todo, args.lanes, args.results, code))

    done = runner.finished(args.results, code)
    records = [done[job.key] for job in wanted if job.key in done]
    body = report.build(records, wanted, reps, args.lanes, code, source, measured)
    report.write(args.out, body)
    print(report.summary(body))
    return 0 if len(records) == len(wanted) else 1


if __name__ == "__main__":
    sys.exit(main())
