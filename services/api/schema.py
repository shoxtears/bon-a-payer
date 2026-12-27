"""``python -m services.api.schema > ui/openapi.json``."""

import asyncio
import json
from pathlib import Path

from temporalio.client import Client

from bap.db import DEFAULT_DSN
from bap.db.store import Database
from bap.workflow.documents import Documents
from services.api.app import create_app
from services.api.context import Context


async def document() -> str:
    """With the demo routes, which the interface also calls. Nothing is connected to."""
    unused = Path("unused")
    context = Context(
        database=Database(DEFAULT_DSN),
        documents=Documents(unused),
        temporal=await Client.connect("127.0.0.1:1", lazy=True),
        task_queue="",
        erp_url="",
        calibration=unused,
        page_cache=unused,
        demo=True,
    )
    return json.dumps(create_app(context).openapi(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    print(asyncio.run(document()), end="")
