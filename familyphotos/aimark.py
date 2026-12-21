"""The "Edited with AI" mark for every picture the app changes with AI (sharpened copies).

The family asked that AI edits are always obvious: a small label in the bottom-right corner of the picture,
and a note in the file's metadata (EXIF ImageDescription and Software) for apps that show those.
"""
from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

LABEL = "Edited with AI"


def _font(px: int):
    try:
        return ImageFont.load_default(size=px)  # Pillow 10.1+: a scalable built-in font
    except TypeError:  # pragma: no cover - older Pillow
        return ImageFont.load_default()


def stamp(im: Image.Image) -> Image.Image:
    """A copy of the picture with the label in the bottom-right corner, sized to the picture."""
    out = im.convert("RGB") if im.mode not in ("RGB", "RGBA") else im.copy()
    w, h = out.size
    px = max(10, round(min(w, h) * 0.035))
    font = _font(px)
    d = ImageDraw.Draw(out, "RGBA")
    l, t, r, b = d.textbbox((0, 0), LABEL, font=font)
    pad, margin = max(3, px // 3), max(4, px // 2)
    bw, bh = r - l + 2 * pad, b - t + 2 * pad
    x0, y0 = w - margin - bw, h - margin - bh
    d.rounded_rectangle((x0, y0, x0 + bw, y0 + bh), radius=pad, fill=(0, 0, 0, 150))
    d.text((x0 + pad - l, y0 + pad - t), LABEL, font=font, fill=(255, 255, 255, 235))
    return out


def mark_exif(exif: Image.Exif) -> Image.Exif:
    """Say in the metadata that AI changed the picture."""
    exif[0x010E] = LABEL  # ImageDescription
    exif[0x0131] = "Hand-Down Drive (Edited with AI)"  # Software
    return exif
