"""``python -m services.gateway``: serve on port 8202, configured by environment variables.

It listens on 127.0.0.1 unless ``BAP_GATEWAY_LISTEN`` says otherwise, as in a pod of its own.
"""

import logging
import os
from pathlib import Path

import uvicorn

from services.gateway.app import Settings, create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    mode = os.environ.get("BAP_GATEWAY_MODE", "replay")
    if mode not in ("live", "record", "replay"):
        raise SystemExit("BAP_GATEWAY_MODE must be live, record or replay")
    settings = Settings(
        mode=mode,
        ledger=Path(os.environ.get("BAP_LEDGER", "var/spend.sqlite3")),
        recordings=Path(os.environ.get("BAP_RECORDINGS", "fixtures/recordings/gateway")),
        key_file=Path(
            os.environ.get("BAP_KEY_FILE", "~/Developer/Dev/portfolio-plans/.env")
        ).expanduser(),
        upstream=os.environ.get("BAP_UPSTREAM_URL", "https://api.anthropic.com"),
        allow_contingency=os.environ.get("BAP_ALLOW_CONTINGENCY") == "1",
    )
    port = int(os.environ.get("BAP_GATEWAY_PORT", "8202"))
    host = os.environ.get("BAP_GATEWAY_LISTEN", "127.0.0.1")
    uvicorn.run(create_app(settings), host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
