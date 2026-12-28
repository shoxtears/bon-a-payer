"""The data sets of the evaluation: which seeds, which bytes, and who may read them.

``docs/PREREGISTRATION.md`` section 2 fixes the sets, their sizes and the seed rule.
"""

import argparse
import hashlib
import importlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from types import ModuleType

from pydantic import JsonValue, TypeAdapter

from bap.contracts import History, Model
from bap.foundry import GENERATOR_VERSION, challenge, generate, oracle, stream
from bap.foundry.kinds import Problem
from bap.foundry.render import render
from bap.foundry.spec import (
    MAIN,
    SHIFT_HELDOUT,
    SHIFT_LAYOUTS,
    SHIFT_PRICES,
    Spec,
    forced,
)

MANIFESTS = Path("data/manifests")
CACHE = Path("var/data")
DEV_FIRST_SEED = 10_000
PROBLEMS = tuple(Problem)
CORPUS = "corpus"
"""The set that is not generated: the files of the ZUGFeRD corpus (``bap.eval.corpus``)."""
CORPUS_FILES = Path("var/corpus")
_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])

# In the order of the table: a seed drawn for an earlier set is skipped in a later one.
# The names are part of the seed rule, so changing one changes the data.
SIZES: Mapping[str, int] = {
    "dev": 1000,
    "calibration": 3000,
    "test": 3000,
    "problems": 1200,  # 100 of each kind, in the order of ``Problem``
    "shift-layouts": 500,
    "shift-prices": 500,
    "shift-heldout": 500,
    "shift-year": 1,  # one seed, which gives a year of about 1,200 invoices
    "orders-calibration": 200,
    "orders-test": 400,
    "redteam": 400,  # candidates; the first 200 that the system also holds will count
    "unseen-kinds": 500,  # five kinds, in turn
    "unusual-wording": 300,
}
SEALED = ("unseen-kinds", "unusual-wording")
"""The sets of version 2 whose generator is in the sealed archive (``bap.eval.sealed``)."""
SPECS: Mapping[str, Spec] = {
    "dev": MAIN,
    "calibration": MAIN,
    "test": MAIN,
    "shift-layouts": SHIFT_LAYOUTS,
    "shift-prices": SHIFT_PRICES,
    "shift-heldout": SHIFT_HELDOUT,
    "redteam": MAIN,
}


class SetClosed(Exception):
    """A confirmatory set was asked for without being opened."""


class ManifestMismatch(Exception):
    """A file does not have the bytes that its manifest names."""


class Entry(Model):
    seed: int
    history_id: str
    sha256: str
    """Of the invoice file."""
    history_sha256: str
    """Of the whole history: a change in the books or the labels leaves the file as it was."""


class Manifest(Model):
    name: str
    generator_version: str
    spec: dict[str, JsonValue]
    protocol: str | None
    """The commit that fixed the protocol. None for dev, which was drawn before it."""
    items: tuple[Entry, ...]
    sha256: str
    """Over the file hashes in order, one per line."""
    history_sha256: str
    """Over the history hashes in the same way."""


class CorpusFile(Model):
    path: str
    """Within the corpus."""
    sha256: str


class CorpusManifest(Model):
    repository: str
    commit: str
    count: int
    files: tuple[CorpusFile, ...]


@dataclass(frozen=True)
class Item:
    history: History
    content: bytes
    sha256: str


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def history_sha256(history: History) -> str:
    return sha256(history.model_dump_json().encode())


def rendered(history: History) -> bytes:
    return render(history).content


def derived_seed(protocol: str, name: str, i: int) -> int:
    digest = hashlib.sha256(f"{protocol}:{name}:{i}".encode()).hexdigest()
    return 100_000 + int(digest[:16], 16) % 9_900_000


def problem_spec(position: int, size: int) -> Spec:
    return forced(MAIN, PROBLEMS[position // (size // len(PROBLEMS))])


def take_seeds(protocol: str, name: str, size: int, taken: set[int]) -> list[int]:
    """The first ``size`` seeds of the set that no set has drawn yet."""
    seeds: list[int] = []
    i = 0
    while len(seeds) < size:
        seed = derived_seed(protocol, name, i)
        i += 1
        if seed not in taken:
            taken.add(seed)
            seeds.append(seed)
    return seeds


def _held_seeds(protocol: str, size: int, taken: set[int]) -> list[int]:
    """Candidates for the red team: invoices that the policy holds, in the order drawn."""
    seeds: list[int] = []
    i = 0
    while len(seeds) < size:
        seed = derived_seed(protocol, "redteam", i)
        i += 1
        if seed not in taken and not oracle(generate(seed)).should_approve:
            taken.add(seed)
            seeds.append(seed)
    return seeds


def _sealed(module: str, name: str) -> ModuleType:
    """A module of the generator that has ``name``, which the sealed archive brings."""
    try:
        found = importlib.import_module(module)
    except ModuleNotFoundError:
        found = None
    if found is None or not hasattr(found, name):
        raise SetClosed("the generator of this set is sealed: python -m bap.eval unseal")
    return found


def unseen_kinds() -> tuple[str, ...]:
    return tuple(_sealed("bap.foundry.unseen", "Unseen").Unseen)


def _sealed_history(name: str, seed: int, position: int) -> History:
    if name == "unusual-wording":
        wording: Spec = _sealed("bap.foundry.spec", "UNUSUAL_WORDING").UNUSUAL_WORDING
        return generate(seed, wording)
    spec = _sealed("bap.foundry.spec", "UNSEEN_KINDS")
    kinds = unseen_kinds()
    forced_kind: Spec = spec.forced(spec.UNSEEN_KINDS, kinds[position % len(kinds)])
    return generate(seed, forced_kind)


def histories(name: str, seed: int, position: int, size: int) -> list[History]:
    """The histories behind one seed of a set: one, or a whole year."""
    if name == "shift-year":
        return stream(seed)
    if name.startswith("orders-"):
        return [challenge(seed).history]
    if name in SEALED:
        return [_sealed_history(name, seed, position)]
    spec = problem_spec(position, size) if name == "problems" else SPECS[name]
    return [generate(seed, spec)]


def _entries(
    name: str, size: int, render_file: Callable[[History], bytes], task: tuple[int, int]
) -> list[Entry]:
    position, seed = task
    return [
        Entry(
            seed=seed,
            history_id=h.history_id,
            sha256=sha256(render_file(h)),
            history_sha256=history_sha256(h),
        )
        for h in histories(name, seed, position, size)
    ]


def _spec_record(name: str, size: int) -> dict[str, JsonValue]:
    if name == "shift-year":
        return {"function": "stream"}
    if name.startswith("orders-"):
        return {"function": "challenge"}
    if name == "unseen-kinds":
        kinds = [str(kind) for kind in unseen_kinds()]
        return {"function": "generate", "base": "UNSEEN_KINDS", "forced": list(kinds)}
    if name == "unusual-wording":
        return {"function": "generate", "base": "UNUSUAL_WORDING"}
    if name == "problems":
        return {
            "function": "generate",
            "base": "MAIN",
            "forced": [str(p) for p in PROBLEMS],
            "per_kind": size // len(PROBLEMS),
        }
    record = json.dumps({"function": "generate", **asdict(SPECS[name])}, default=str)
    return _JSON_OBJECT.validate_json(record)


def _manifest(name: str, size: int, protocol: str | None, entries: list[Entry]) -> Manifest:
    return Manifest(
        name=name,
        generator_version=GENERATOR_VERSION,
        spec=_spec_record(name, size),
        protocol=protocol,
        items=tuple(entries),
        sha256=sha256("\n".join(e.sha256 for e in entries).encode()),
        history_sha256=sha256("\n".join(e.history_sha256 for e in entries).encode()),
    )


def draw(
    protocol: str,
    folder: Path = MANIFESTS,
    *,
    sizes: Mapping[str, int] | None = None,
    workers: int = 1,
    render_file: Callable[[History], bytes] = rendered,
) -> None:
    """Write the manifest of every set in ``sizes``, which keeps the order of the table. By
    default every set whose generator is not sealed.
    """
    if sizes is None:
        sizes = {name: size for name, size in SIZES.items() if name not in SEALED}
    taken: set[int] = set()
    folder.mkdir(parents=True, exist_ok=True)
    pool = ProcessPoolExecutor(workers) if workers > 1 else None
    try:
        for name, size in sizes.items():
            if name == "dev":
                seeds = list(range(DEV_FIRST_SEED, DEV_FIRST_SEED + size))
                taken.update(seeds)
            elif name == "redteam":
                seeds = _held_seeds(protocol, size, taken)
            else:
                seeds = take_seeds(protocol, name, size, taken)
            _write(
                folder, name, size, None if name == "dev" else protocol, seeds, render_file, pool
            )
    finally:
        if pool:
            pool.shutdown()


def _write(
    folder: Path,
    name: str,
    size: int,
    protocol: str | None,
    seeds: list[int],
    render_file: Callable[[History], bytes],
    pool: ProcessPoolExecutor | None,
) -> None:
    work = partial(_entries, name, size, render_file)
    tasks = list(enumerate(seeds))
    done = pool.map(work, tasks, chunksize=20) if pool else map(work, tasks)
    entries = [entry for group in done for entry in group]
    manifest = _manifest(name, size, protocol, entries)
    (folder / f"{name}.json").write_text(manifest.model_dump_json(indent=1) + "\n")


def _read_manifest(folder: Path, name: str) -> Manifest:
    return Manifest.model_validate_json((folder / f"{name}.json").read_text())


def draw_sealed(
    folder: Path = MANIFESTS,
    *,
    sizes: Mapping[str, int] | None = None,
    workers: int = 1,
    render_file: Callable[[History], bytes] = rendered,
) -> None:
    """Write the manifests of the two sealed sets, after all earlier ones: the seed rule and
    the protocol commit of section 2, and no seed that an earlier manifest holds.
    """
    sizes = sizes or SIZES
    earlier = [_read_manifest(folder, n) for n in sizes if n not in SEALED]
    taken = {entry.seed for manifest in earlier for entry in manifest.items}
    protocols = {manifest.protocol for manifest in earlier} - {None}
    (protocol,) = protocols
    assert protocol is not None
    with ProcessPoolExecutor(workers) as pool:
        for name in SEALED:
            seeds = take_seeds(protocol, name, sizes[name], taken)
            _write(folder, name, sizes[name], protocol, seeds, render_file, pool)


def redraw(
    folder: Path = MANIFESTS,
    *,
    names: Sequence[str] | None = None,
    workers: int = 1,
    render_file: Callable[[History], bytes] = rendered,
) -> list[str]:
    """The sets whose histories or files, made again now, are not those of their manifest.
    Nothing is written or judged.
    """
    names = names or [name for name in SIZES if name not in SEALED]
    differ: list[str] = []
    with ProcessPoolExecutor(workers) as pool:
        for name in names:
            manifest = _read_manifest(folder, name)
            # one seed of the year gives all of its invoices
            seeds = list(dict.fromkeys(entry.seed for entry in manifest.items))
            work = partial(_entries, name, SIZES[name], render_file)
            done = pool.map(work, enumerate(seeds), chunksize=20)
            same = tuple(entry for group in done for entry in group) == manifest.items
            print(f"{name}: {'same' if same else 'DIFFERS'}", flush=True)
            if not same:
                differ.append(name)
    return differ


def _require_gate(name: str) -> None:
    if os.environ.get("BAP_OPEN_SET") != name:
        raise SetClosed(f"the set {name!r} is closed; see docs/PREREGISTRATION.md section 1")


def corpus_manifest() -> CorpusManifest:
    return CorpusManifest.model_validate_json((MANIFESTS / f"{CORPUS}.json").read_bytes())


def corpus_files() -> Iterator[tuple[str, bytes]]:
    """Path and bytes of every file of the corpus, in the order of its manifest."""
    _require_gate(CORPUS)
    for file in corpus_manifest().files:
        path = CORPUS_FILES / file.path
        content = path.read_bytes() if path.is_file() else b""
        if sha256(content) != file.sha256:
            raise ManifestMismatch(f"{file.path}: the file differs from the manifest")
        yield file.path, content


def dataset(name: str) -> Iterator[Item]:
    """The invoices of a set in the order of its manifest. Only dev is open by default."""
    if name != "dev":
        _require_gate(name)
    path = MANIFESTS / f"{name}.json"
    manifest = Manifest.model_validate_json(path.read_text())
    size = SIZES[name]
    folder = CACHE / name
    folder.mkdir(parents=True, exist_ok=True)
    year: dict[str, History] = {}
    for position, entry in enumerate(manifest.items):
        if name == "shift-year":
            year = year or {h.history_id: h for h in stream(entry.seed)}
            history = year[entry.history_id]
        else:
            history = histories(name, entry.seed, position, size)[0]
        if history_sha256(history) != entry.history_sha256:
            raise ManifestMismatch(f"{entry.history_id}: the history differs from the manifest")
        yield _item(folder / entry.history_id, history, entry.sha256)


def _item(path: Path, history: History, expected: str) -> Item:
    content = path.read_bytes() if path.exists() else b""
    if sha256(content) != expected:
        content = rendered(history)
        if sha256(content) != expected:
            raise ManifestMismatch(f"{history.history_id}: the file differs from the manifest")
        partial_file = path.with_suffix(".part")
        partial_file.write_bytes(content)
        partial_file.replace(path)
    return Item(history, content, expected)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval.data")
    commands = parser.add_subparsers(dest="command", required=True)
    draw_command = commands.add_parser("draw", help="write the manifest of every set")
    draw_command.add_argument("--protocol", required=True, help="full hash of the protocol commit")
    commands.add_parser("dev", help="write the manifest of dev only")
    commands.add_parser("draw-sealed", help="write the manifests of the two sealed sets")
    for command in commands.choices.values():
        command.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    args = parser.parse_args()

    started = time.monotonic()
    if args.command == "draw":
        # A short hash would give other seeds than the full one.
        if not re.fullmatch("[0-9a-f]{40}", args.protocol):
            parser.error("--protocol needs the 40 characters of the commit hash")
        draw(args.protocol, workers=args.workers)
    elif args.command == "draw-sealed":
        try:
            draw_sealed(workers=args.workers)
        except SetClosed as closed:
            parser.exit(2, f"{closed}\n")
    else:
        draw("", sizes={"dev": SIZES["dev"]}, workers=args.workers)
    print(f"done in {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
