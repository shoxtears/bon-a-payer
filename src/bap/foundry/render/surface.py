"""A ReportLab canvas with the origin at the top left, and the fonts of the layouts."""

# The ReportLab stubs leave most parameters untyped. Only this module calls the canvas.
# pyright: reportUnknownMemberType=false

import io
from functools import cache
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

FONT_DIR = Path(__file__).parents[4] / "assets" / "fonts"
A4 = (595.28, 841.89)
INK = "#1a1a1a"


@cache
def font(family: str, style: str = "Regular") -> str:
    """The name under which the font is registered."""
    name = f"{family}-{style}"
    pdfmetrics.registerFont(TTFont(name, FONT_DIR / f"{name}.ttf"))
    return name


def width(text: str, name: str, size: float) -> float:
    return pdfmetrics.stringWidth(text, name, size)


def wrap(text: str, name: str, size: float, room: float) -> list[str]:
    """Lines no wider than ``room``. A word that is wider on its own is cut."""
    lines: list[str] = []
    current = ""
    for word in text.split(" "):
        joined = f"{current} {word}" if current else word
        if width(joined, name, size) <= room:
            current = joined
            continue
        if current:
            lines.append(current)
        while width(word, name, size) > room and len(word) > 1:
            cut = len(word) - 1
            while cut > 1 and width(word[:cut], name, size) > room:
                cut -= 1
            lines.append(word[:cut])
            word = word[cut:]
        current = word
    return [*lines, current]


class Surface:
    """Pages of one size. ``y`` grows downwards and names the baseline of a text."""

    def __init__(self, family: str, landscape: bool, title: str, author: str, subject: str):
        self.width, self.height = A4[::-1] if landscape else A4
        self._out = io.BytesIO()
        self._canvas = Canvas(
            self._out,
            pagesize=(self.width, self.height),
            invariant=1,
            pageCompression=1,
            # Otherwise every page names Helvetica, which a PDF/A file may not use unembedded.
            initialFontName=font(family),
        )
        self._canvas.setTitle(title)
        self._canvas.setAuthor(author)
        self._canvas.setSubject(subject)

    def text(
        self,
        x: float,
        y: float,
        text: str,
        name: str,
        size: float,
        color: str = INK,
        align: str = "left",
    ) -> None:
        if not text:
            return
        if align != "left":
            x -= width(text, name, size) / (1 if align == "right" else 2)
        self._canvas.setFillColor(HexColor(color))
        self._canvas.setFont(name, size)
        self._canvas.drawString(x, self.height - y, text)

    def line(self, x0: float, y0: float, x1: float, y1: float, color: str, weight: float) -> None:
        self._canvas.setStrokeColor(HexColor(color))
        self._canvas.setLineWidth(weight)
        self._canvas.line(x0, self.height - y0, x1, self.height - y1)

    def rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        fill: str | None = None,
        stroke: str | None = None,
    ) -> None:
        """``y`` is the top edge."""
        if fill:
            self._canvas.setFillColor(HexColor(fill))
        if stroke:
            self._canvas.setStrokeColor(HexColor(stroke))
            self._canvas.setLineWidth(0.7)
        self._canvas.rect(x, self.height - y - h, w, h, stroke=bool(stroke), fill=bool(fill))

    def circle(self, x: float, y: float, radius: float, color: str) -> None:
        self._canvas.setFillColor(HexColor(color))
        self._canvas.circle(x, self.height - y, radius, stroke=0, fill=1)

    def polygon(self, points: list[tuple[float, float]], color: str) -> None:
        self._canvas.setFillColor(HexColor(color))
        path = self._canvas.beginPath()
        path.moveTo(points[0][0], self.height - points[0][1])
        for x, y in points[1:]:
            path.lineTo(x, self.height - y)
        path.close()
        self._canvas.drawPath(path, stroke=0, fill=1)

    def next_page(self) -> None:
        self._canvas.showPage()

    def finish(self) -> bytes:
        self._canvas.showPage()
        self._canvas.save()
        return self._out.getvalue()


def image_pdf(pages: list[tuple[bytes, tuple[float, float]]]) -> bytes:
    """A PDF in which each page is one JPEG of the given size in points, and nothing else."""
    out = io.BytesIO()
    canvas = Canvas(out, invariant=1, initialFontName=font("WorkSans"))
    for jpeg, size in pages:
        canvas.setPageSize(size)
        canvas.drawImage(ImageReader(io.BytesIO(jpeg)), 0, 0, *size)
        canvas.showPage()
    canvas.save()
    return out.getvalue()
