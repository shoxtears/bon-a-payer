"""What an operator does with worker versions. ``temporal worker deployment`` does the same.

    python -m ops.upgrade.deployment build-id            # of the installed code
    python -m ops.upgrade.deployment current BUILD_ID    # deploy it, or roll back to it
    python -m ops.upgrade.deployment show                # versions and their open invoices

The deployment has the name of the task queue (``BAP_TASK_QUEUE``).
"""

import argparse
import asyncio
import os

from temporalio.api.deployment.v1 import WorkerDeploymentInfo
from temporalio.api.enums.v1 import VersionDrainageStatus
from temporalio.api.workflowservice.v1 import (
    DescribeWorkerDeploymentRequest,
    SetWorkerDeploymentCurrentVersionRequest,
)
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

from bap.workflow.worker import TASK_QUEUE, build_id, connect

# The server learns of a version from the first poll of its worker.
NOT_YET = (RPCStatusCode.NOT_FOUND, RPCStatusCode.FAILED_PRECONDITION)


async def set_current(client: Client, name: str, version: str, patience: float = 30) -> None:
    """New invoices go to ``version``; an empty one turns routing by version off."""
    request = SetWorkerDeploymentCurrentVersionRequest(
        namespace=client.namespace, deployment_name=name, build_id=version, identity="bap-operator"
    )
    async with asyncio.timeout(patience):
        while True:
            try:
                await client.workflow_service.set_worker_deployment_current_version(request)
                return
            except RPCError as error:
                if error.status not in NOT_YET:
                    raise
                await asyncio.sleep(0.5)


async def describe(client: Client, name: str) -> WorkerDeploymentInfo:
    request = DescribeWorkerDeploymentRequest(namespace=client.namespace, deployment_name=name)
    response = await client.workflow_service.describe_worker_deployment(request)
    return response.worker_deployment_info


async def open_invoices(client: Client, name: str, version: str) -> int:
    query = f"TemporalWorkerDeploymentVersion='{name}:{version}' AND ExecutionStatus='Running'"
    return (await client.count_workflows(query)).count


async def show(client: Client, name: str) -> None:
    info = await describe(client, name)
    current = info.routing_config.current_deployment_version.build_id
    for summary in info.version_summaries:
        version = summary.deployment_version.build_id
        drainage = VersionDrainageStatus.Name(summary.drainage_status).rsplit("_", 1)[-1]
        state = "current" if version == current else drainage.lower()
        print(f"{version}  {state:12}  open: {await open_invoices(client, name, version)}")


async def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build-id")
    commands.add_parser("current").add_argument("version")
    commands.add_parser("show")
    args = parser.parse_args()
    if args.command == "build-id":
        print(build_id())
        return
    client = await connect(os.environ.get("BAP_TEMPORAL", "127.0.0.1:7233"))
    name = os.environ.get("BAP_TASK_QUEUE", TASK_QUEUE)
    if args.command == "current":
        await set_current(client, name, args.version)
    else:
        await show(client, name)


if __name__ == "__main__":
    asyncio.run(main())
