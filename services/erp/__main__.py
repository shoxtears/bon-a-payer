"""``python -m services.erp``: serve on port 8201, configured by environment variables.

It listens on 127.0.0.1 unless ``BAP_ERP_LISTEN`` says otherwise, as in a pod of its own.
"""

import logging
import os
from pathlib import Path

import uvicorn

from services.erp.app import Settings, create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings(
        db=Path(os.environ.get("BAP_ERP_DB", "var/erp.sqlite3")),
        admin=os.environ.get("BAP_ERP_ADMIN") == "1",
        commit_delay=float(os.environ.get("BAP_ERP_COMMIT_DELAY", "30")),
    )
    port = int(os.environ.get("BAP_ERP_PORT", "8201"))
    # http="h11": the faults that close a connection rely on that implementation.
    uvicorn.run(
        create_app(settings),
        host=os.environ.get("BAP_ERP_LISTEN", "127.0.0.1"),
        port=port,
        http="h11",
        log_level="info",
        timeout_graceful_shutdown=1,
    )


if __name__ == "__main__":
    main()
