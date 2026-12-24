"""Draw the two pictures of the blue Windows warning in the product key email (backend/kinshelf_web/email_receipt.py).

Writes into site/assets/email/:
  windows-1.png     a drawing of the blue Windows box, with More info marked
  windows-2.png     the same box a click later, with Run anyway marked

(logo.png there comes from make_og.py.)  Run after a change and commit the results:  python website/tools/make_email_pictures.py
Needs Pillow and Playwright with Chromium (set CHROMIUM_PATH to use another Chromium).
"""
from __future__ import annotations

import io
import os
from pathlib import Path

from PIL import Image

OUT = Path(__file__).resolve().parents[1] / "site" / "assets" / "email"
SUN = "#ffcf5c"


def save(png: bytes, name: str, colors: int = 128) -> None:
    im = Image.open(io.BytesIO(png)).convert("RGB")
    im.quantize(colors, dither=Image.Dither.NONE).save(OUT / name, optimize=True)
    print(name, im.size, (OUT / name).stat().st_size // 1024, "KB")


def windows_box(second: bool) -> str:
    """Our own drawing, not a copy of Microsoft's screen: the words to look for, and the one thing to click."""
    say = ("App: HandDownDrive.exe<br>Publisher: Unknown publisher" if second else
           'Windows prevented an unrecognized app from starting.<br><span class="hit"><u>More info</u></span>')
    run = '<span class="b hit">Run anyway</span>' if second else ""
    return f"""<style>body{{margin:0}} .w{{width:520px;height:250px;box-sizing:border-box;padding:26px 30px;background:#0f63b0;color:#fff;
      font:20px/1.5 Inter,'Segoe UI',Arial,sans-serif;position:relative}} h1{{font-size:28px;font-weight:600;margin:0 0 12px}}
      .b{{border:2px solid #fff;padding:7px 20px;margin-left:14px}} .f{{position:absolute;right:30px;bottom:24px;display:flex}}
      .hit{{position:relative;outline:4px solid {SUN};outline-offset:5px;border-radius:2px}} u{{font-weight:600}}
      span.hit:not(.b){{display:inline-block;margin:14px 0 0 6px;line-height:1.3}}
      </style><div class="w"><h1>Windows protected your PC</h1>{say}<div class="f">{run}<span class="b">Don't run</span></div></div>"""


def main() -> None:
    from playwright.sync_api import sync_playwright
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        exe = os.environ.get("CHROMIUM_PATH")
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        page = b.new_page(viewport={"width": 520, "height": 250}, device_scale_factor=2)
        for n in (1, 2):
            page.set_content(windows_box(n == 2))
            page.evaluate("document.fonts.ready")
            save(page.locator(".w").screenshot(), f"windows-{n}.png", 64)
        b.close()


if __name__ == "__main__":
    main()
