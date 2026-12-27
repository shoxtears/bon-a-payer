"""``python -m bap.eval freeze`` and ``python -m bap.eval open <set>``."""

import argparse
from collections.abc import Sequence

from bap.eval import freeze
from bap.eval import open as access


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m bap.eval")
    commands = parser.add_subparsers(dest="command", required=True)
    freeze_command = commands.add_parser("freeze", help="write docs/FREEZE.json")
    freeze_command.add_argument("--again", help="why an earlier freeze is replaced")
    open_command = commands.add_parser("open", help="open a confirmatory set and log it")
    open_command.add_argument("set")
    open_command.add_argument("--again", help="why the set is opened once more")
    args = parser.parse_args(argv)
    try:
        if args.command == "freeze":
            frozen = freeze.freeze(reason=args.again, opened=access.any_opened())
            print(f"{freeze.FILE}: commit {frozen.git_commit}, {len(frozen.files)} files")
        else:
            opening = access.open_set(args.set, args.again)
            print(f"opened {opening.set} at {opening.time:%Y-%m-%d %H:%M} UTC, logged")
    except freeze.Refused as refused:
        parser.exit(2, f"{refused}\n")


if __name__ == "__main__":
    main()
