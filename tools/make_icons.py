"""Draw the Hand-Down Drive logo into the Windows icon and the README picture.

The full icon is familyphotos/web/logo.svg; at 32 px and below the simpler drawing in
familyphotos/web/favicon.svg is used (bigger photo, no sleeve), as on the website.

Run after changing the logo:  python tools/make_icons.py
Needs Playwright with Chromium (it renders the SVG exactly as the app's window does) and Pillow.
Writes assets/kinshelf.ico (16-256 px, used for the exe, window and taskbar) and assets/kinshelf-256.png.
"""
from __future__ import annotations

import io
import os
import sys

from PIL import Image

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SVG = os.path.join(HERE, "familyphotos", "web", "logo.svg")
SMALL_SVG = os.path.join(HERE, "familyphotos", "web", "favicon.svg")
SMALL_MAX = 32  # sizes up to this use the favicon drawing
OUT = os.path.join(HERE, "assets")
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def render(svg: str, sizes) -> dict[int, Image.Image]:
    from playwright.sync_api import sync_playwright

    out = {}
    with sync_playwright() as p:
        exe = os.environ.get("CHROMIUM_PATH")  # a Chromium that is not Playwright's own
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        for s in sizes:
            page = b.new_page(viewport={"width": s, "height": s})
            page.set_content('<body style="margin:0">' + svg.replace("<svg ", f'<svg width="{s}" height="{s}" ', 1) + "</body>")
            png = page.screenshot(omit_background=True, clip={"x": 0, "y": 0, "width": s, "height": s})
            out[s] = Image.open(io.BytesIO(png)).convert("RGBA")
            page.close()
        b.close()
    return out


def main() -> None:
    svg = open(SVG, encoding="utf-8").read()
    small = open(SMALL_SVG, encoding="utf-8").read()
    imgs = render(svg, [s for s in SIZES if s > SMALL_MAX])
    imgs.update(render(small, [s for s in SIZES if s <= SMALL_MAX]))
    os.makedirs(OUT, exist_ok=True)
    big = imgs[256]
    big.save(os.path.join(OUT, "kinshelf-256.png"))
    big.save(os.path.join(OUT, "kinshelf.ico"), sizes=[(s, s) for s in SIZES],
             append_images=[imgs[s] for s in SIZES if s != 256])
    print("wrote", os.path.join(OUT, "kinshelf.ico"), file=sys.stderr)


if __name__ == "__main__":
    main()
