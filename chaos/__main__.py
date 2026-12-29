"""``python -m chaos run --out reports/fault_matrix.json``; ``--cells`` runs a part.

The whole matrix holds a lock, a part only with ``--lock``.
"""

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import sys
import time
from collections.abc import Generator
from pathlib import Path

import bap
from chaos import report, runner
from chaos.lane import ROOT
from chaos.matrix import SYSTEMS, Group

LOCK = Path(os.environ.get("BAP_HEAVY_LOCK", ROOT / "var/heavy.lock"))
OWNER = "bon-a-payer"
STOPS = (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)


@contextlib.contextmanager
def heavy_lock(wait: float = 10.0) -> Generator[None]:
    """One heavy job at a time on this machine; point several checkouts to one lock with
    BAP_HEAVY_LOCK. Never takes another's.

    Tried often: another holder may leave it free for no more than a minute or two.
    """
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    taken = False
    try:
        while not taken:
            try:
                LOCK.mkdir()
                taken = True
                (LOCK / "owner").write_text(OWNER)
            except FileExistsError:
                logging.debug("the heavy lock is taken")
                time.sleep(wait)
        yield
    finally:
        if taken:
            (LOCK / "owner").unlink(missing_ok=True)
            LOCK.rmdir()


def _stop(number: int, _: object) -> None:
    # A second signal must not cut the cleanup short.
    signal.signal(number, signal.SIG_IGN)
    raise KeyboardInterrupt


def stop_on_signals() -> None:
    """A stop by signal unwinds the stack, so that the lock is released."""
    for number in STOPS:
        if signal.getsignal(number) != signal.SIG_IGN:  # nohup ignores the hangup
            signal.signal(number, _stop)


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
    command.add_argument("--lock", action="store_true", help="take the heavy lock for a part too")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    package = Path(bap.__file__).resolve()
    if not package.is_relative_to((ROOT / "src").resolve()):
        parser.error(
            f"bap is loaded from {package}, not from {ROOT / 'src'}: what runs would not be what "
            "is fingerprinted. Use the environment of this checkout (uv sync --frozen)."
        )
    stop_on_signals()

    reps = {Group.SINGLE: args.singles, Group.PAIR: args.pairs, Group.CANCEL: args.singles}
    patterns = [p for p in args.cells.split(",") if p]
    systems = [s.strip() for s in args.systems.split(",")]
    wanted = runner.jobs(reps, patterns, systems)
    code = runner.fingerprint()
    source = report.source()
    todo = runner.remaining(wanted, args.results, code)
    logging.info("%d runs wanted, %d to do", len(wanted), len(todo))
    # A part is light enough to run beside others; the whole matrix takes the machine.
    locked = args.lock or (not patterns and set(systems) == set(SYSTEMS))
    if locked:
        logging.info("waiting for the heavy lock")
    with heavy_lock() if locked else contextlib.nullcontext():
        commit = str(source["git_commit"])
        measured = asyncio.run(runner.run(todo, args.lanes, args.results, code, commit))

    found = runner.lines(args.results, code)
    body = report.build(found, wanted, reps, args.lanes, code, source, measured)
    report.write(args.out, body)
    print(report.summary(body))
    missing = runner.remaining(wanted, args.results, code)
    return 1 if missing or measured.code_changed else 0


if __name__ == "__main__":
    sys.exit(main())
