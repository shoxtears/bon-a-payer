"""Run by ``bap.eval.v1`` with the frozen source of version 1 on the path: every module it
imports is the one of version 1. It takes the invoices as files and judges them with stored
answers only.
"""

import os
import sys
from pathlib import Path

from bap.contracts import History
from bap.eval import data, readings, results


def main() -> None:
    name, handed, out, tag = sys.argv[1:]
    # the frozen source has a fixed number
    readings.WORKERS = int(os.environ.get("BAP_WORKERS", str(readings.WORKERS)))
    items: list[data.Item] = []
    for position, line in enumerate((Path(handed) / "items.jsonl").read_text().splitlines()):
        content = (Path(handed) / str(position)).read_bytes()
        history = History.model_validate_json(line)
        items.append(data.Item(history, content, data.sha256(content)))
    area = results.REHEARSAL if tag.startswith("v1-rehearsal") else results.CONFIRMATORY
    rows = readings.judged_rows(name, items, area, label=tag, send=False)
    results.write_rows(Path(out), rows)
    print(f"version 1 judged {len(rows)} invoices of {name}")


if __name__ == "__main__":
    main()
