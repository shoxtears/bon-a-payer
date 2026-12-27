"""``python -m bap.demo.record``: record the model's answers that the demo replays.

A development tool. It asks a gateway in live mode once for each file that has pages, and writes
the recording that a gateway in replay mode will look up. Run it in the demo image: the request
holds the page as drawn there. ``BAP_GATEWAY_URL`` and ``BAP_GATEWAY_HOST`` (the Host header
that the gateway accepts) say where it is.
"""

import os

import anthropic

from bap.demo import files
from bap.extract.router import Router
from bap.read.container import open_file
from bap.workflow.worker import GATEWAY_URL
from services.gateway.client import budget_errors
from services.gateway.recordings import JSON_OBJECT, Recordings

LABEL = "demo"


def main() -> None:
    headers = {"x-bap-label": LABEL}
    if host := os.environ.get("BAP_GATEWAY_HOST"):
        headers["host"] = host
    client = anthropic.Anthropic(
        base_url=os.environ.get("BAP_GATEWAY_URL", GATEWAY_URL),
        api_key="unused",  # the gateway holds the key
        default_headers=headers,
    )
    router = Router(client)
    recordings = Recordings(files.FIXTURES / "recordings")
    for invoice in files.manifest().invoices:
        content = files.content(invoice)
        if open_file(content).media_type != "application/pdf":
            continue
        params = router.arm_for(content).request(content)
        sent = JSON_OBJECT.validate_python(dict(params))
        if recordings.load(sent, 0) is not None:
            print(f"{invoice.file}: already recorded")
            continue
        with budget_errors():
            answer = client.messages.with_raw_response.create(**params)
        recordings.save(sent, 0, JSON_OBJECT.validate_json(answer.text()))
        print(f"{invoice.file}: recorded")


if __name__ == "__main__":
    main()
