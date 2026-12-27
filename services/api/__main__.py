"""``python -m services.api``: serve on port 8200, configured by environment variables.

It listens on 127.0.0.1 unless ``BAP_API_HOST`` says otherwise, as it must in a container.
"""

import asyncio
import logging
import os

import uvicorn

from bap import telemetry
from bap.db import DEFAULT_DSN
from bap.db.migrate import migrate
from services.api.app import create_app
from services.api.context import from_env
from services.api.gauges import watch
from services.api.intake import sweep_forever


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    env = os.environ.get
    dsn = env("BAP_DATABASE_URL", DEFAULT_DSN)
    demo = env("BAP_DEMO") == "1"
    if demo:
        from bap.demo.database import create_database

        await create_database(dsn)
    await migrate(dsn)
    if demo:
        from bap.demo.crash import prepare

        await prepare(dsn)
    telemetry.start("api")  # before the client of Temporal is made
    context = await from_env(os.environ)
    watch(context)
    config = uvicorn.Config(
        create_app(context),
        host=env("BAP_API_HOST", "127.0.0.1"),
        port=int(env("BAP_API_PORT", "8200")),
        # Open event streams would keep the process alive.
        timeout_graceful_shutdown=2,
    )
    sweeper = asyncio.create_task(sweep_forever(context))
    try:
        await uvicorn.Server(config).serve()
    finally:
        sweeper.cancel()
        telemetry.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
