"""The API, killed between the row of a file and the start of its workflow. For test_intake."""

import asyncio
import os
import signal
from dataclasses import replace

import uvicorn

from services.api import intake
from services.api.app import create_app
from services.api.context import from_env


async def die(point: str) -> None:
    if point == intake.STORED:
        os.kill(os.getpid(), signal.SIGKILL)


async def main() -> None:
    context = replace(await from_env(os.environ), probe=die)
    port = int(os.environ["BAP_API_PORT"])
    await uvicorn.Server(uvicorn.Config(create_app(context), port=port)).serve()


if __name__ == "__main__":
    asyncio.run(main())
