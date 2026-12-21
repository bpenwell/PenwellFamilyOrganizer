"""Browser tests for the full-screen viewer: the page behind it can't scroll, and the mouse wheel zooms the photo.

Skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
import os

import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url  # noqa: F401  (fixture)
from .test_ui_gallery import page  # noqa: F401  (fixture)

if not os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    pytest.importorskip("playwright.sync_api")


def _open_photo(pg):
    # big tiles, so the gallery is taller than the window and could scroll
    pg.eval_on_selector("#tile-size", "r => { r.value = 480; r.dispatchEvent(new Event('input', {bubbles: true})); }")
    pg.evaluate("window.scrollTo(0, 0)")
    pg.locator("#grid .cell:not(:has(.vid)) img").first.click()
    pg.wait_for_selector(".viewer .stage img")
    pg.wait_for_timeout(300)


def _zoom(pg):
    return pg.eval_on_selector(".viewer .stage img", "i => i.style.scale || '1'")


def test_page_behind_full_screen_photo_does_not_scroll(page):  # noqa: F811
    pg = page
    _open_photo(pg)
    y = pg.evaluate("window.scrollY")
    assert pg.evaluate("document.documentElement.scrollHeight > innerHeight + 200")  # the page could scroll
    assert pg.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden"
    pg.mouse.move(100, 400)
    pg.mouse.wheel(0, 600)
    pg.keyboard.press("PageDown")
    pg.wait_for_timeout(200)
    assert pg.evaluate("window.scrollY") == y
    pg.keyboard.press("Escape")
    pg.wait_for_selector(".viewer", state="detached")
    assert pg.evaluate("getComputedStyle(document.documentElement).overflow") != "hidden"
    assert pg.evaluate("window.scrollY") == y  # back where it was
    assert pg.errors == []


def test_mouse_wheel_zooms_the_photo(page):  # noqa: F811
    pg = page
    _open_photo(pg)
    y = pg.evaluate("window.scrollY")
    box = pg.eval_on_selector(".viewer .stage img", "i => { const r = i.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }")
    pg.mouse.move(box[0] + 40, box[1] + 20)
    pg.mouse.wheel(0, -100)
    pg.mouse.wheel(0, -100)
    pg.wait_for_timeout(100)
    z = float(_zoom(pg))
    assert 1.4 < z < 1.8, z
    assert pg.locator(".viewer .stage.zoomed").count() == 1
    # drag moves it around
    before = pg.eval_on_selector(".viewer .stage img", "i => i.style.translate")
    pg.mouse.down()
    pg.mouse.move(box[0] - 60, box[1] - 40, steps=4)
    pg.mouse.up()
    assert pg.eval_on_selector(".viewer .stage img", "i => i.style.translate") != before
    # zooming out stops at the fitted size
    for _ in range(10):
        pg.mouse.wheel(0, 100)
    pg.wait_for_timeout(100)
    assert _zoom(pg) == "1"
    assert pg.locator(".viewer .stage.zoomed").count() == 0
    # keys, and the next photo starts fitted
    pg.keyboard.press("+")
    assert float(_zoom(pg)) > 1
    pg.keyboard.press("0")
    assert _zoom(pg) == "1"
    pg.keyboard.press("+")
    pg.keyboard.press("ArrowRight")
    pg.wait_for_timeout(300)
    assert _zoom(pg) == "1"
    assert pg.evaluate("window.scrollY") == y
    assert pg.errors == []
