"""The launcher now lives in ``bap.orders.contained``; this path still runs it.

Standard library only, so it also works under ``python -I -S``.
"""

import runpy
from pathlib import Path

if __name__ == "__main__":
    launcher = Path(__file__).parents[2] / "src" / "bap" / "orders" / "contained.py"
    runpy.run_path(str(launcher), run_name="__main__")
