"""Version 1 of the program, run from its frozen commit (protocol section 8).

``python -m bap.eval.v1 <set>`` lets it judge a set of version 2: it gets the files, books and
labels of the set and the stored page answers, and writes its own rows. The generator is the
one of the working tree, for the labels of the two new sets, which version 1 does not know.
``gate`` runs its own gate. Both need the frozen commit in the history of the repository.
"""

import argparse
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path

from bap.eval import data, freeze, readings, results

DRIVER = Path(__file__).with_name("v1_rows.py")
SETS = ("dev", "calibration", "test", "shift-heldout", "unseen-kinds", "unusual-wording")


@contextmanager
def frozen_source(root: Path) -> Generator[Path]:
    """``src``, ``services`` and the policy as frozen for version 1, in a temporary folder."""
    commit = freeze.load(root, 1).git_commit
    done = subprocess.run(  # noqa: S603
        ["git", "archive", commit, "src", "services", "docs/POLICY.md"],  # noqa: S607
        cwd=root,
        capture_output=True,
        check=False,
    )
    if done.returncode:
        raise freeze.Refused(
            f"the frozen commit {commit[:12]} of version 1 is not in this repository: "
            "fetch the whole history (fetch-depth: 0 in CI)"
        )
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
            archive.extractall(folder, filter="data")
        yield Path(folder)


def _run(source: Path, root: Path, *args: str) -> int:
    """A Python that imports the frozen packages and works in the repository."""
    env = os.environ | {"PYTHONPATH": os.pathsep.join((str(source / "src"), str(source)))}
    # -P: neither the folder of the script nor the current one is searched for modules
    done = subprocess.run([sys.executable, "-P", *args], cwd=root, env=env, check=False)  # noqa: S603
    return done.returncode


def gate(root: Path) -> int:
    with frozen_source(root) as source:
        return _run(source, root, "-m", "bap.eval.gate")


def judge(name: str, area: results.Area, root: Path = Path()) -> Path:
    """Let version 1 judge the invoices of a set and write its rows."""
    out = results.v1_rows(area, name)
    if out.parent == results.CONFIRMATORY.runs:
        raise freeze.Refused(f"{out} holds the rows of version 1's own run")
    items = readings.items_of(name, area)
    with frozen_source(root) as source, tempfile.TemporaryDirectory() as handed:
        generator = source / "src/bap/foundry"
        shutil.rmtree(generator)
        shutil.copytree(root / "src/bap/foundry", generator)
        with (Path(handed) / "items.jsonl").open("w") as lines:
            for position, item in enumerate(items):
                (Path(handed) / str(position)).write_bytes(item.content)
                lines.write(item.history.model_dump_json() + "\n")
        tag = f"v1-{'rehearsal-' if area.rehearsal else ''}{name}"
        if _run(source, root, str(DRIVER), name, handed, str(out.resolve()), tag):
            raise freeze.Refused("version 1 did not finish")
    return out


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval.v1")
    parser.add_argument("set", choices=SETS)
    parser.add_argument("--rehearsal", action="store_true", help="a half of dev stands in")
    args = parser.parse_args(argv)
    area = results.area_of(2, args.rehearsal)
    try:
        print(f"wrote {judge(args.set, area)}")
    except (freeze.Refused, data.SetClosed) as refused:
        parser.exit(2, f"{refused}\n")


if __name__ == "__main__":
    main()
