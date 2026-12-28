"""Opening a confirmatory set, and the log of every opening (protocol section 1).

A set is opened once. The commands that run on it afterwards read the log, check the freeze
again and then let ``data.dataset`` give out that set.
"""

import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from bap.contracts import Model
from bap.eval import data, freeze
from bap.eval.freeze import Refused

LOG = Path("runs/test_access.log")
LOGS = {1: LOG, 2: Path("runs/v2/test_access.log")}
GATE = "BAP_OPEN_SET"


class Opening(Model):
    time: datetime
    commit: str
    frozen_commit: str
    set: str
    again: str | None = None
    """Why the set was opened once more."""


def openings(name: str, root: Path = Path(), version: int = 1) -> list[Opening]:
    path = root / LOGS[version]
    if not path.exists():
        return []
    found = [Opening.model_validate_json(line) for line in path.read_text().splitlines()]
    return [opening for opening in found if opening.set == name]


def any_opened(root: Path = Path(), version: int = 1) -> bool:
    return (root / LOGS[version]).exists()


def unchanged(root: Path, version: int) -> freeze.Freeze:
    frozen = freeze.load(root, version)
    if found := freeze.differences(frozen, root):
        raise Refused("the working tree is not the frozen one:\n" + "\n".join(found[:20]))
    return frozen


def matches_manifest(name: str) -> None:
    """Read every file of the set, drawn again where it is generated, and compare the hashes."""
    before = os.environ.get(GATE)
    os.environ[GATE] = name
    try:
        for _ in data.corpus_files() if name == data.CORPUS else data.dataset(name):
            pass
    finally:
        if before is None:
            del os.environ[GATE]
        else:
            os.environ[GATE] = before


def open_set(
    name: str,
    again: str | None = None,
    *,
    root: Path = Path(),
    check_data: Callable[[str], None] = matches_manifest,
    version: int = 1,
) -> Opening:
    if name == "dev" or name not in (*data.SIZES, data.CORPUS):
        raise Refused(f"{name!r} is not a confirmatory set")
    frozen = unchanged(root, version)
    if openings(name, root, version) and not again:
        raise Refused(f"{name!r} was opened before: a second opening needs --again with the reason")
    try:
        check_data(name)
    except data.ManifestMismatch as mismatch:
        raise Refused(f"the data does not match its manifest: {mismatch}") from mismatch
    opening = Opening(
        time=datetime.now(UTC),
        commit=freeze.head(root),
        frozen_commit=frozen.git_commit,
        set=name,
        again=again,
    )
    log_opening(opening, root, version)
    return opening


def log_opening(opening: Opening, root: Path, version: int) -> None:
    (root / LOGS[version]).parent.mkdir(parents=True, exist_ok=True)
    with (root / LOGS[version]).open("a") as log:
        log.write(opening.model_dump_json() + "\n")


def require_logged(name: str, *, root: Path = Path(), version: int = 1) -> None:
    """Let this process read an opened set, whatever the code is now. Only for
    ``confirm reissue``, which exists to check code that changed after the freeze.
    """
    if not openings(name, root, version):
        raise Refused(f"the set {name!r} is closed: python -m bap.eval open {name}")
    os.environ[GATE] = name


def require_open(name: str, *, root: Path = Path(), version: int = 1) -> None:
    """Let this process read an opened set, if the tree is still the frozen one."""
    if openings(name, root, version):
        unchanged(root, version)
    require_logged(name, root=root, version=version)
