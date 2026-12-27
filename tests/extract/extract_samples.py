"""A small invoice made by hand, and a model client that answers from a recording."""

# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownLambdaType=false
# reportlab, pypdf and RapidOCR come without types.

import io
import json
from pathlib import Path

import anthropic
import httpx2
from pypdf import PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

RECORDINGS = Path(__file__).parents[2] / "fixtures/recordings/extract"

_TEXT = (
    (40, 800, "Atelier Exemple SARL"),
    (40, 785, "SIREN : 123456782"),
    (40, 770, "TVA : FR32123456782"),
    (400, 800, "Facture n° FA-0042"),
    (400, 785, "Date 3 mars 2026"),
    (400, 770, "Commande BC-7788"),
    (400, 720, "Facturé à"),
    (400, 705, "Maison Vasseur"),
    (40, 660, "Réf."),
    (110, 660, "Désignation"),
    (320, 660, "Qté"),
    (360, 660, "Unité"),
    (420, 660, "P.U. HT"),
    (480, 660, "TVA"),
    (525, 660, "Montant HT"),
    (40, 640, "AB-12"),
    (110, 640, "Farine de seigle"),
    (320, 640, "12,5"),
    (360, 640, "kg"),
    (420, 640, "2,40 €"),
    (480, 640, "5,5 %"),
    (525, 640, "30,00 €"),
    (400, 590, "Total HT"),
    (525, 590, "30,00 €"),
    (400, 575, "Total TVA"),
    (525, 575, "1,65 €"),
    (400, 560, "Total TTC"),
    (525, 560, "31,65 €"),
    (40, 520, "IBAN : FR76 3000 6000 0112 3456 7890 189"),
)


def invoice_pdf(xml: bytes | None = None) -> bytes:
    buffer = io.BytesIO()
    sheet = canvas.Canvas(buffer, pagesize=A4, invariant=True)
    sheet.setFont("Helvetica", 10)
    for x, y, text in _TEXT:
        sheet.drawString(x, y, text)
    sheet.showPage()
    sheet.save()
    if xml is None:
        return buffer.getvalue()
    writer = PdfWriter(clone_from=io.BytesIO(buffer.getvalue()))
    writer.add_attachment("factur-x.xml", xml)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def message(text: str, stop_reason: str = "end_turn") -> dict[str, object]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 200},
    }


def client(response: dict[str, object], seen: list[bytes] | None = None) -> anthropic.Anthropic:
    """Answers every request with ``response`` and notes what was sent."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request.content)
        return httpx2.Response(200, json=response)

    http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(answer))
    return anthropic.Anthropic(base_url="http://test.invalid", api_key="dummy", http_client=http)


def recorded(name: str) -> dict[str, object]:
    return json.loads((RECORDINGS / f"{name}.json").read_text())
