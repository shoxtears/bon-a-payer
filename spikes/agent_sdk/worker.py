"""The worker that run.py starts and kills."""

import asyncio
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from temporalio import activity
from temporalio.client import Client
from temporalio.worker import Worker

from spikes.agent_sdk.agent_call import agent_call
from spikes.agent_sdk.workflow import TASK_QUEUE, AgentCall, Job


@activity.defn(name="agent-call")
async def run_agent(job: Job) -> dict[str, Any]:
    attempt = activity.info().attempt
    workdir = Path(job.workdir) / f"attempt-{attempt}"
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "activity-started").write_text(str(time.time()))
    call = asyncio.create_task(
        agent_call(
            job.prompt,
            base_url=sys.argv[1],
            workdir=workdir,
            label=f"{job.label}/attempt-{attempt}",
            tool_delay=job.tool_delay if attempt == 1 else 0.0,
            contained=job.contained,
        )
    )
    while not call.done():
        activity.heartbeat()
        await asyncio.wait({call}, timeout=1)
    return asdict(call.result())


async def main() -> None:
    client = await Client.connect("127.0.0.1:7233")
    async with Worker(client, task_queue=TASK_QUEUE, workflows=[AgentCall], activities=[run_agent]):
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
