"""Makes an image-only PDF that looks like a scan of the page. All parameters come from the seed."""

import importlib
import io
import random

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from bap.contracts import History
from bap.foundry.render.surface import FONT_DIR, image_pdf

INKS = ((40, 60, 160), (170, 40, 40), (30, 30, 30))
STAMPS = ("REÇU", "COMPTABILITÉ", "COPIE", "À CONTRÔLER")


def _pages(pdf: bytes, dpi: int, grey: bool) -> list[tuple[Image.Image, tuple[float, float]]]:
    """Each page as an image, with its size in points. pypdfium2 has no types."""
    document = importlib.import_module("pypdfium2").PdfDocument(pdf)
    pages: list[tuple[Image.Image, tuple[float, float]]] = []
    for page in document:
        image: Image.Image = page.render(scale=dpi / 72, grayscale=grey).to_pil()
        size: tuple[float, float] = page.get_size()
        pages.append((image.convert("L" if grey else "RGB"), size))
    document.close()
    return pages


def _mark(rng: random.Random, image: Image.Image, dpi: int) -> Image.Image:
    """A stamp or a scribble. The ink is thin and see-through, so what it crosses stays legible."""
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    ink = (*rng.choice(INKS), rng.randint(90, 140))
    unit = dpi / 72
    x = rng.uniform(0.1, 0.65) * image.width
    y = rng.uniform(0.15, 0.8) * image.height
    if rng.random() < 0.5:
        label = rng.choice(STAMPS)
        face = ImageFont.truetype(FONT_DIR / "WorkSans-Bold.ttf", round(17 * unit))
        box = draw.textbbox((x, y), label, font=face)
        pad = 7 * unit
        frame = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)
        draw.rectangle(frame, outline=ink, width=round(2 * unit))
        draw.text((x, y), label, font=face, fill=ink)
        turn = rng.uniform(-18, 18)
        layer = layer.rotate(turn, Image.Resampling.BICUBIC, center=(x, y))
    else:  # a handwritten-looking stroke
        points = [(x, y)]
        for _ in range(rng.randint(12, 28)):
            x += rng.uniform(-4, 11) * unit
            y += rng.uniform(-8, 8) * unit
            points.append((x, y))
        draw.line(points, fill=ink, width=max(1, round(1.1 * unit)), joint="curve")
    return Image.alpha_composite(image.convert("RGBA"), layer).convert(image.mode)


def _degrade(
    rng: random.Random, noise: np.random.Generator, image: Image.Image, angle: float, blur: float
) -> Image.Image:
    paper = 255 if image.mode == "L" else (255, 255, 255)
    image = image.rotate(angle, Image.Resampling.BILINEAR, fillcolor=paper)
    image = image.filter(ImageFilter.GaussianBlur(blur))
    pixels = np.asarray(image, dtype=np.float32)
    height, width = pixels.shape[:2]
    # Uneven light: a slope across the sheet.
    across = np.linspace(0, rng.uniform(-1, 1), width, dtype=np.float32)
    down = np.linspace(0, rng.uniform(-1, 1), height, dtype=np.float32)
    light = 0.95 + rng.uniform(0.03, 0.09) * (across[None, :] + down[:, None]) / 2
    if pixels.ndim == 3:
        light = light[:, :, None]
    grain = noise.standard_normal((height, width), dtype=np.float32) * rng.uniform(1.5, 7)
    if pixels.ndim == 3:
        grain = grain[:, :, None]
    return Image.fromarray(np.clip(pixels * light + grain, 0, 255).astype(np.uint8))


def scan(history: History, pdf: bytes) -> bytes:
    rng = random.Random(f"scan:{history.seed}")  # noqa: S311
    noise = np.random.default_rng(history.seed)
    dpi = rng.randint(110, 200)
    grey = rng.random() < 0.5
    angle = rng.uniform(-2, 2)
    blur = rng.uniform(0.2, 0.8)
    quality = rng.randint(35, 80)
    marked = rng.random() < 0.35

    scanned: list[tuple[bytes, tuple[float, float]]] = []
    for number, (image, size) in enumerate(_pages(pdf, dpi, grey)):
        if marked and number == 0:
            image = _mark(rng, image, dpi)
        jpeg = io.BytesIO()
        tilt = angle + rng.uniform(-0.2, 0.2) * (number > 0)
        _degrade(rng, noise, image, tilt, blur).save(jpeg, "JPEG", quality=quality)
        scanned.append((jpeg.getvalue(), size))
    return image_pdf(scanned)
