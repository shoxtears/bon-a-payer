"""Page words as plain text that keeps rows and columns."""

from collections.abc import Sequence
from statistics import median

from bap.read.page import Page


def laid_out(pages: Sequence[Page]) -> str:
    """One text line per visual line, each word at a column that matches its place."""
    out: list[str] = []
    for number, page in enumerate(pages, start=1):
        out.append(f"=== page {number} of {len(pages)} ===")
        widths = [(w.x1 - w.x0) / len(w.text) for line in page.lines for w in line]
        column = median(widths) if widths else 1.0
        for line in page.lines:
            text = ""
            for word in line:
                gap = round(word.x0 / column) - len(text)
                text += " " * max(gap, 1 if text else 0) + word.text
            out.append(text)
    return "\n".join(out)
