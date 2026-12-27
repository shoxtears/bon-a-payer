"""Version 2 of the worker, for the demo: a copy of the installed code with ``v2.patch``.

It adds a column (migration 005) and a step of the workflow after the decision.
"""

import shutil
import subprocess
from pathlib import Path

import bap

PATCH = Path(__file__).with_name("v2.patch")


def build(directory: Path) -> Path:
    """The folder to put first on ``PYTHONPATH``."""
    installed = Path(bap.__file__).parent
    shutil.copytree(installed, directory / "bap", ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run(  # noqa: S603
        ["patch", "-p1", "--forward", "--fuzz=0", "-i", str(PATCH)],  # noqa: S607
        cwd=directory,
        check=True,
        capture_output=True,
    )
    return directory
