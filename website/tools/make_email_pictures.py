"""Make the pictures in the product key email (backend/kinshelf_web/email_guide.py).

Writes into site/assets/email/:
  logo.png          the lockup from brand/, on the email's own background (so dark mode can't swallow it)
  windows-1.png     a drawing of the blue Windows box, with More info marked
  windows-2.png     the same box a click later, with Run anyway marked
  app-unlock.png    the real app asking for a key, with the box and the button to use marked (made-up drive)

Run after the logo or the app's key question changes and commit the results:  python website/tools/make_email_pictures.py
Needs the app's requirements, Pillow and Playwright with Chromium.
"""
from __future__ import annotations

import base64
import io
import os
import sys
import tempfile
import threading
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "website" / "site" / "assets" / "email"
MILK, WALNUT, RUST, SUN = "#fffaf0", "#3b2416", "#b0451c", "#ffcf5c"
SIGNING_KEY = "11" * 32   # only for this made-up drive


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


def drawings(browser) -> None:
    page = browser.new_page(viewport={"width": 520, "height": 250}, device_scale_factor=2)
    for n in (1, 2):
        page.set_content(windows_box(n == 2))
        page.evaluate("document.fonts.ready")
        save(page.locator(".w").screenshot(), f"windows-{n}.png", 64)
    svg = (ROOT / "brand" / "lockup-light-transparent.svg").read_text("utf-8")
    page.set_content(f'<body style="margin:0;background:{MILK}"><div id="l" style="width:300px">'
                     + svg.replace("<svg ", '<svg style="display:block;width:300px;height:auto" ', 1) + "</div>")
    save(page.locator("#l").screenshot(), "logo.png")
    page.close()


def app_unlock(browser, work: str) -> None:
    sys.path[:0] = [str(ROOT), str(ROOT / "website" / "backend")]
    from kinshelf_web import licence
    os.environ.update(FAMILYPHOTOS_DATA=work + "/data", FAMILYPHOTOS_NO_UPDATE_CHECK="1", FAMILYPHOTOS_NO_AUTOIMPORT="1",
                      KINSHELF_LICENCE_PUBLIC_KEY=licence.public_key_hex(SIGNING_KEY), KINSHELF_SITE_URL="http://127.0.0.1:9")
    from tests.sample_drive import build
    os.environ["FAMILYPHOTOS_ROOTS"] = build(work + "/drive")
    from familyphotos import drives, scanner, server
    from familyphotos.catalog import Library
    d = drives.list_drives()[0]
    job = scanner.ScanJob(Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Family Photos", d["volume_id"], "drive")).start()
    job._thread.join()
    server.STATE.__init__()
    server.open_library(d["volume_id"])
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    font = base64.b64encode((ROOT / "website/site/assets/roboto-slab-700.woff2").read_bytes()).decode()
    page = browser.new_page(viewport={"width": 560, "height": 1100}, device_scale_factor=2)
    page.goto(f"http://127.0.0.1:{srv.server_address[1]}/")
    dlg = page.locator(".modal.licence-choice")
    dlg.wait_for()
    # Rockwell is the app's heading font on Windows; this computer draws its look-alike
    page.add_style_tag(content=f"@font-face{{font-family:Rockwell;src:url(data:font/woff2;base64,{font})}}")
    dlg.locator(".uw-buyer").fill("you@example.com")
    page.evaluate("document.activeElement.blur()")
    page.wait_for_timeout(500)
    spots = [dlg.locator(".uw-buyer"), dlg.get_by_role("button", name="Email me a link")]
    boxes = [s.bounding_box() for s in spots]
    for spot in spots:
        spot.evaluate(f"e => {{ e.style.outline = '4px solid {SUN}'; e.style.outlineOffset = '-1px'; }}")
    box = dlg.bounding_box()
    save(page.screenshot(clip={"x": box["x"], "y": box["y"] + 2, "width": box["width"],
                               "height": boxes[1]["y"] + boxes[1]["height"] + 12 - box["y"]}), "app-unlock.png")
    page.close()
    srv.shutdown()


def main() -> None:
    from playwright.sync_api import sync_playwright
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work, sync_playwright() as p:
        browser = p.chromium.launch()
        drawings(browser)
        app_unlock(browser, work)
        browser.close()


if __name__ == "__main__":
    main()
    os._exit(0)   # the app's helper threads don't hold this up
