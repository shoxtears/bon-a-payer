"""``python -m services.gateway``: serve on port 8202, configured by environment variables.

It listens on 127.0.0.1 unless ``BAP_GATEWAY_LISTEN`` says otherwise, as in a pod of its own, where
``BAP_ALLOWED_HOSTS`` also names its Service. ``live`` and ``record`` need ``BAP_KEY_FILE``, a file
with a line ``ANTHROPIC_API_KEY=...``.
"""

import logging
import os
from pathlib import Path

import uvicorn

from bap import telemetry
from services.gateway.app import Settings, create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    mode = os.environ.get("BAP_GATEWAY_MODE", "replay")
    if mode not in ("live", "record", "replay"):
        raise SystemExit("BAP_GATEWAY_MODE must be live, record or replay")
    named = os.environ.get("BAP_ALLOWED_HOSTS", "").split(",")
    hosts = tuple(name.strip() for name in named if name.strip())
    if any("*" in name for name in hosts):
        raise SystemExit("BAP_ALLOWED_HOSTS takes host names, not patterns")
    key_file = os.environ.get("BAP_KEY_FILE")
    if not key_file and mode != "replay":
        raise SystemExit("BAP_KEY_FILE must name the file that holds the API key")
    # No client spans: the upstream is Anthropic, which gets no ``traceparent`` from us.
    telemetry.start("gateway", clients=False)
    settings = Settings(
        mode=mode,
        ledger=Path(os.environ.get("BAP_LEDGER", "var/spend.sqlite3")),
        recordings=Path(os.environ.get("BAP_RECORDINGS", "fixtures/recordings/gateway")),
        key_file=Path(key_file or os.devnull).expanduser(),
        upstream=os.environ.get("BAP_UPSTREAM_URL", "https://api.anthropic.com"),
        allow_contingency=os.environ.get("BAP_ALLOW_CONTINGENCY") == "1",
        allowed_hosts=hosts,
    )
    port = int(os.environ.get("BAP_GATEWAY_PORT", "8202"))
    host = os.environ.get("BAP_GATEWAY_LISTEN", "127.0.0.1")
    uvicorn.run(create_app(settings), host=host, port=port, log_level="info")
    telemetry.shutdown()


if __name__ == "__main__":
    main()
