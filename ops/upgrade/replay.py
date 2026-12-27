"""Can the code on ``PYTHONPATH`` continue this history? Exit status 1 and the reason if not.

``python -m ops.upgrade.replay <history.json>``
"""

import asyncio
import sys
from pathlib import Path

from temporalio.client import WorkflowHistory
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Replayer

from bap.workflow.workflow import InvoiceWorkflow


async def main(file: Path) -> int:
    replayer = Replayer(
        workflows=[InvoiceWorkflow], data_converter=pydantic_data_converter, debug_mode=True
    )
    history = WorkflowHistory.from_json("replayed", file.read_text())
    result = await replayer.replay_workflow(history, raise_on_replay_failure=False)
    if result.replay_failure is None:
        return 0
    print(f"{type(result.replay_failure).__name__}: {result.replay_failure}")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(Path(sys.argv[1]))))
