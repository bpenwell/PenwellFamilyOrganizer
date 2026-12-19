"""Browser tests for gallery.js: picture size control and sticky month headings.

Skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
import os

import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url  # noqa: F401  (fixture)

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def page(app_url):  # noqa: F811
    with playwright.sync_playwright() as p:
        exe = next((x for x in ("/usr/bin/google-chrome", "/opt/pw-browsers/chromium") if os.path.exists(x)), None)
        try:
            browser = p.chromium.launch(executable_path=exe) if exe and exe.endswith("chrome") else p.chromium.launch()
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page(viewport={"width": 1200, "height": 800})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(app_url + "#/photos?mode=gallery")
        pg.wait_for_selector(".cell")
        pg.errors = errors
        yield pg
        browser.close()


def _tile_width(pg):
    return pg.eval_on_selector(".cell", "c => c.getBoundingClientRect().width")


def _set_size(pg, px):
    pg.eval_on_selector("#tile-size", "(r, v) => { r.value = v; r.dispatchEvent(new Event('input', {bubbles: true})); }", str(px))


def test_tile_size_changes_and_is_remembered(page):
    pg = page
    pg.wait_for_selector("#gtools #tile-size")
    _set_size(pg, 100)
    small = _tile_width(pg)
    _set_size(pg, 280)
    big = _tile_width(pg)
    assert big > small * 1.8, (small, big)
    assert pg.evaluate("localStorage.getItem('fp.tile')") == "280"

    pg.reload()
    pg.wait_for_selector("#gtools #tile-size")
    pg.wait_for_selector(".cell")
    assert pg.eval_on_selector("#tile-size", "r => r.value") == "280"
    assert abs(_tile_width(pg) - big) < 2
    # only one control, even after the view re-renders
    pg.goto(pg.url.split("#")[0] + "#/photos?mode=gallery&q=")
    pg.wait_for_selector(".cell")
    assert pg.locator("#gtools .tile-size").count() == 1
    assert pg.errors == []


def test_month_headings_stick_and_pictures_show(page):
    pg = page
    pos = pg.eval_on_selector("#grid .month", "m => getComputedStyle(m).position")
    assert pos == "sticky"
    # header height matches the sticky offset closely enough that headings don't hide under it
    hh = pg.eval_on_selector("header.top", "e => e.getBoundingClientRect().height")
    assert 40 <= hh <= 60
    pg.wait_for_function("[...document.querySelectorAll('#grid .cell img')].every(i => i.complete)")
    assert pg.locator("#grid .cell img.loading").count() == 0
    assert pg.errors == []
