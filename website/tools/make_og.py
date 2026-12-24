"""Redraw the website's logo files from the brand kit in brand/ (the repository root).

Writes into site/ (or the folder given as the first argument, with an assets/ folder inside):
  assets/logo.svg             full icon (site header)
  assets/favicon.svg          the simpler drawing for 32 px and below (browser tabs)
  favicon.ico                 16, 32 and 48 px, for browsers and crawlers that ask for /favicon.ico
  assets/apple-touch-icon.png 180 px, full-bleed (iOS rounds the corners itself)
  assets/icon-512.png         square logo for search engines and app stores
  assets/og.png               1200x630 link preview card
  assets/email/family-*       the pictures and logo in the emails with a product key (twice the size they're shown at)

Run after a logo change and commit the results:  python website/tools/make_og.py
Needs Pillow and Playwright with Chromium (set CHROMIUM_PATH to use another Chromium).
"""
from __future__ import annotations

import io
import os
import shutil
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
BRAND = ROOT / "brand"
SITE = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "site"


def render(jobs: list[tuple[str, int, int]]) -> list[Image.Image]:
    """Render (svg file name in brand/, width, height) to RGBA images, exactly as a browser draws them."""
    from playwright.sync_api import sync_playwright

    out = []
    with sync_playwright() as p:
        exe = os.environ.get("CHROMIUM_PATH")
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        page = b.new_page()
        for name, w, h in jobs:
            svg = (BRAND / name).read_text(encoding="utf-8")
            svg = svg.replace('<svg ', f'<svg style="display:block;width:{w}px;height:{h}px" ', 1)
            page.set_viewport_size({"width": w, "height": h})
            page.set_content('<body style="margin:0;background:transparent">' + svg + "</body>")
            png = page.screenshot(omit_background=True, clip={"x": 0, "y": 0, "width": w, "height": h})
            out.append(Image.open(io.BytesIO(png)).convert("RGBA"))
        b.close()
    return out


def main() -> None:
    assets = SITE / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(BRAND / "icon.svg", assets / "logo.svg")
    shutil.copyfile(BRAND / "favicon.svg", assets / "favicon.svg")
    f16, f32, i48, touch, i512, og = render([
        ("favicon.svg", 16, 16), ("favicon.svg", 32, 32), ("icon.svg", 48, 48),
        ("icon-maskable.svg", 180, 180), ("icon.svg", 512, 512), ("og-card.svg", 1200, 630),
    ])
    i48.save(SITE / "favicon.ico", format="ICO", sizes=[(16, 16), (32, 32), (48, 48)], append_images=[f16, f32])
    touch.convert("RGB").save(assets / "apple-touch-icon.png", optimize=True)
    i512.save(assets / "icon-512.png", optimize=True)
    og.convert("RGB").save(assets / "og.png", optimize=True)
    (assets / "email").mkdir(exist_ok=True)
    logo, hero, sofa = render([("email-family-logo.svg", 620, 112), ("email-family-hero.svg", 1200, 500),
                               ("email-family-sofa.svg", 1200, 400)])
    logo.convert("RGB").quantize(128).save(assets / "email" / "family-logo.png", optimize=True)
    hero.convert("RGB").save(assets / "email" / "family-hero.jpg", quality=84, optimize=True)
    sofa.convert("RGB").save(assets / "email" / "family-sofa.jpg", quality=84, optimize=True)
    print("wrote", SITE, file=sys.stderr)


if __name__ == "__main__":
    main()
