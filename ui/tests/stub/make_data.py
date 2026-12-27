"""``.venv/bin/python -m ui.tests.stub.make_data``: the stub's invoices from ``fixtures/demo``.

The recorded model answers are replayed in this process and judged by the project's own code, so
that the stub shows real values, evidence boxes and check sentences. No service is used.
"""

import json
from pathlib import Path

from anthropic import Anthropic
from anthropic.types import Message
from PIL import Image

from bap.contracts import InvoiceDoc, Records
from bap.demo import files
from bap.extract.arms import answer_of
from bap.extract.router import Router
from bap.pipeline import assess, read_invoice, source_of, supplier_of, xml_of
from bap.workflow.activities import named_orders
from services.api import pages, views
from services.gateway.recordings import JSON_OBJECT, Recordings

OUT = Path("ui/tests/stub/data")
CHOSEN = (
    "01",
    "02",
    "04",
    "08",
    "09",
    "10",
    "11",
    "15",
    "16",
    "17",
    "18",
    "20",
    "21",
    "22",
    "23",
    "25",
)


def world_of(worlds: tuple[Records, ...], doc: InvoiceDoc) -> Records:
    return next(w for w in worlds if supplier_of(doc, w.suppliers))


def main() -> None:
    router = Router(Anthropic(api_key="unused"))  # only builds requests and parses answers
    recordings = Recordings(files.FIXTURES / "recordings")
    worlds = files.worlds()
    found: list[dict[str, object]] = []
    for invoice in files.manifest().invoices:
        number = invoice.file[:2]
        if number not in CHOSEN:
            continue
        content = files.content(invoice)
        page = None
        if not invoice.file.endswith(".xml"):
            arm = router.arm_for(content)
            sent = JSON_OBJECT.validate_python(dict(arm.request(content)))
            recorded = recordings.load(sent, 0)
            assert recorded is not None, invoice.file
            message = Message.model_validate(recorded)
            page = arm.read(content, answer_of(message, batch=False)).doc
        doc0 = xml_of(content) or page
        assert doc0 is not None
        records = world_of(worlds, doc0)
        reading = read_invoice(content, page, records)
        judged = assess(reading, records, invoice.received_on)
        doc = source_of(reading)
        supplier_id = supplier_of(doc, records.suppliers)
        supplier = next(s for s in records.suppliers if s.supplier_id == supplier_id)
        sizes = pages.sizes(content)
        for n in range(1, len(sizes) + 1):
            path = OUT / f"page-{number}-{n}.png"
            path.unlink(missing_ok=True)
            pages.image(content, n, path)
            # Sixteen greys are enough for a fixture and keep the repository small.
            Image.open(path).convert("L").quantize(16).save(path, optimize=True)
        checks = [views._with_evidence(c, reading.page, reading.xml) for c in judged.checks]
        request = judged.request
        found.append(
            {
                "file": invoice.file,
                "supplier": supplier.company.name,
                "values": judged.values.model_dump(mode="json"),
                "checks": [c.model_dump(mode="json") for c in checks],
                "xml": None if reading.xml is None else reading.xml.model_dump(mode="json"),
                "page": None if reading.page is None else reading.page.model_dump(mode="json"),
                "bindings": [b.model_dump(mode="json") for b in reading.bindings],
                "orders": {
                    "named": list(named_orders(doc)),
                    "link": None if judged.link is None else judged.link.model_dump(mode="json"),
                },
                "request": None if request is None else request.model_dump(mode="json"),
                "pages": [s.model_dump(mode="json") for s in sizes],
            }
        )
        print(invoice.file, supplier.company.name, judged.values.total_gross, len(sizes))
    # One invoice to a line: it is data for a fixture, and nobody edits it.
    lines = [json.dumps(i, ensure_ascii=False, separators=(",", ":")) for i in found]
    (OUT / "invoices.json").write_text("[\n" + ",\n".join(lines) + "\n]\n")


if __name__ == "__main__":
    main()
