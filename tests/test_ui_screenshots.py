"""Browser test for Manage › Screenshots: the reasons, keeping, Clear all, and the Maybe group."""
import os

import pytest
from PIL import Image, ImageDraw

from familyphotos import screenshots

from .test_app import env, scan  # noqa: F401  (fixture)
from .test_ui_organize import page  # noqa: F401  (fixture)
from .waiting import wait_for

CHAT = [("Are you coming on Sunday?", 0), ("Yes! We bring the cake", 1), ("Alex wants to see the boat", 0), ("Then we go to the lake after lunch", 1)]


def _chat(path, n, size=(585, 1266), app="Messages"):
    """A made-up phone screen."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im = Image.new("RGB", size, (248, 248, 250))
    d = ImageDraw.Draw(im)
    k = size[0] / 585
    d.rectangle((0, 0, size[0], 110 * k), fill=((60, 120, 90), (70, 90, 150), (150, 90, 60))[n % 3])
    d.text((30 * k, 60 * k), f"{app} {n}", fill="white", font_size=int(30 * k))
    for i in range(4):
        text, mine = CHAT[(i + n) % 4]
        y = (170 + i * 150) * k
        x = (150 if mine else 25) * k
        d.rounded_rectangle((x, y, x + 410 * k, y + 95 * k), 22 * k, fill=(205, 235, 210) if mine else (225, 226, 232))
        d.text((x + 18 * k, y + 32 * k), text, fill=(30, 30, 30), font_size=int(22 * k))
    im.save(path)


@pytest.fixture()
def shots(page, env):  # noqa: F811
    from familyphotos import server

    lib = server.STATE.lib
    for i in range(7):
        _chat(os.path.join(env, "Phone", f"Screenshot_2023010{i + 1}-101500.png"), i)
    _chat(os.path.join(env, "Phone", "Screenshots", "recipe.png"), 8, app="Recipes")
    _chat(os.path.join(env, "Phone", "IMG_4001.png"), 9, (1170, 2532), "Map")
    scan(lib)
    c = lib.conn()
    heart = c.execute("SELECT id FROM photos WHERE path='Phone/Screenshots/recipe.png'").fetchone()[0]
    c.execute("UPDATE photos SET priority=1 WHERE id=?", (heart,))
    c.commit()
    return lib


def _shot(page, name, full=False):  # noqa: F811
    d = os.environ.get("SHOTS_DIR")
    if d:
        for scheme, width in (("light", 1280), ("dark", 1280), ("phone", 390)):
            page.emulate_media(color_scheme="dark" if scheme == "dark" else "light")
            page.set_viewport_size({"width": width, "height": 860})
            page.wait_for_timeout(300)
            page.screenshot(path=f"{d}/{name}-{scheme}.png")
        page.emulate_media(color_scheme="light")
        page.set_viewport_size({"width": 1280, "height": 860})


def test_keep_clear_all_and_maybe(page, shots, env):  # noqa: F811
    page.goto(page.url.split("#")[0] + "#/manage")
    page.reload()
    page.wait_for_selector(".next-up:not(.counting) h3:has-text('Screenshots')")
    _shot(page, "manage")
    page.click(".next-go")
    page.wait_for_selector(".shots-view .blur-tile")
    assert page.locator(".blur-tile").count() == 8
    why = page.locator(".shots-why").all_inner_texts()
    assert "Named as a screenshot" in why and any("From a Screenshots folder" in w and "A favorite" in w for w in why)
    _shot(page, "page")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # keep one, and take that back
    page.locator(".blur-tile:has-text('Screenshot_20230101') .pick").check()
    page.click("button:has-text('Keep these')")
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 7")
    page.click(".toast-act")
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 8")
    # every sure one but the favorite, and back again
    page.click(".shots-all")
    page.wait_for_selector(".modal:has-text('Archive or delete 7 files?')")
    assert "every page" in page.inner_text(".modal") and "Also take the one you used" in page.inner_text(".modal")
    # with the box ticked it takes the whole list, and the title and the button say so
    page.check(".modal .shots-used")
    page.wait_for_selector(".modal:has-text('Archive or delete 8 files?') button:has-text('Archive 8 files')")
    assert page.locator(".modal").count() == 1
    page.uncheck(".modal .shots-used")
    page.wait_for_selector(".modal:has-text('Archive or delete 7 files?')")
    _shot(page, "ask")
    page.click(".modal .actions button.primary")
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 1", timeout=20000)
    assert not os.path.exists(os.path.join(env, "Phone", "Screenshot_20230101-101500.png"))
    # only the one somebody used is left: "Clear all" is about that one now, so nobody goes page by page
    page.click(".shots-all:has-text('Clear all 1')")
    page.wait_for_selector(".modal:has-text('You used this one')")
    page.click(".modal .actions button.primary")
    wait_for(lambda: not os.path.exists(os.path.join(env, "Phone", "Screenshots", "recipe.png")), "archiving the last one")
    # Maybe: listed apart, and never all at once
    page.click(".shots-view .seg button:has-text('Maybe')")
    page.wait_for_selector(".shots-why:has-text('Same size as a phone screen')")
    assert page.locator(".shots-all").count() == 0
    assert screenshots.count(shots) == 1 and not page.errors
