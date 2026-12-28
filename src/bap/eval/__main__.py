"""``python -m bap.eval freeze``, ``open <set>``, ``unseal`` and ``check-sets``, for version 2."""

import argparse
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from bap.eval import data, freeze, sealed
from bap.eval import open as access


def unseal(root: Path = Path(), base: str = sealed.BASE) -> list[str]:
    """Unpack the sealed archive into the frozen tree, and log that it was opened."""
    frozen = access.unchanged(root, 2)
    opening = access.Opening(
        time=datetime.now(UTC),
        commit=freeze.head(root),
        frozen_commit=frozen.git_commit,
        set="sealed-archive",
    )
    sealed.members(root)  # the right archive, before anything is logged
    access.log_opening(opening, root, 2)
    return sealed.unpack(root, base)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval")
    commands = parser.add_subparsers(dest="command", required=True)
    freeze_command = commands.add_parser("freeze", help="write docs/FREEZE.v2.json")
    freeze_command.add_argument("--again", help="why an earlier freeze is replaced")
    open_command = commands.add_parser("open", help="open a confirmatory set and log it")
    open_command.add_argument("set")
    open_command.add_argument("--again", help="why the set is opened once more")
    unsealing = commands.add_parser("unseal", help="unpack the sealed archive")
    check = commands.add_parser("check-sets", help="draw the earlier sets again and compare")
    for command in (unsealing, check):
        command.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    try:
        match args.command:
            case "freeze":
                opened = access.any_opened(version=2)
                frozen = freeze.freeze(reason=args.again, opened=opened, version=2)
                print(f"{freeze.FILES[2]}: commit {frozen.git_commit}, {len(frozen.files)} files")
            case "open":
                opening = access.open_set(args.set, args.again, version=2)
                print(f"opened {opening.set} at {opening.time:%Y-%m-%d %H:%M} UTC, logged")
            case "unseal":
                changed = unseal()
                print(f"unpacked; existing files that changed (git diff): {', '.join(changed)}")
                # a new process, which imports the generator as it is now
                workers = ["--workers", str(args.workers)]
                again = [sys.executable, "-m", "bap.eval", "check-sets", *workers]
                sys.exit(subprocess.run(again, check=False).returncode)  # noqa: S603
            case _:
                found = data.redraw(workers=args.workers)
                print(f"sets drawn again: {len(found)} differ from their manifest {found}")
                if found:
                    sys.exit(1)
    except (freeze.Refused, sealed.NotTheArchive) as refused:
        parser.exit(2, f"{refused}\n")


if __name__ == "__main__":
    main()
