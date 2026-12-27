"""One workflow with one activity, which is the agent call."""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

TASK_QUEUE = "bap-spike-agent-sdk"
HEARTBEAT_TIMEOUT_SECONDS = 5


@dataclass
class Job:
    prompt: str
    workdir: str
    label: str
    tool_delay: float
    """Applies to the first attempt only, so that the retry finishes quickly."""
    contained: bool


@workflow.defn
class AgentCall:
    @workflow.run
    async def run(self, job: Job) -> dict[str, Any]:
        return await workflow.execute_activity(
            "agent-call",
            job,
            result_type=dict[str, Any],
            start_to_close_timeout=timedelta(seconds=90),
            heartbeat_timeout=timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS),
            retry_policy=RetryPolicy(maximum_attempts=2),
        )
