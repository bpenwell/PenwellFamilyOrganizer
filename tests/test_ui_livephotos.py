"""Browser test: a Live Photo is marked LIVE in the grid, and the viewer plays its clip over the photo."""
import os
import threading

import pytest

from familyphotos import drives
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401
from .test_livephotos import phone  # noqa: F401

playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def page(phone, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page(viewport={"width": 1280, "height": 800})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(url + "#/photos?q=live+photos")
        pg.errors = errors
        yield pg
        browser.close()
    srv.shutdown()
    srv.server_close()


def test_live_badge_and_play_in_viewer(page):  # noqa: F811
    page.wait_for_selector(".cell .live-badge")
    assert page.locator(".cell").count() == 3 and page.locator(".cell .live-badge").count() == 3
    page.locator('.cell img[alt="IMG_0001.HEIC"]').click()
    page.wait_for_selector(".viewer .live-play")
    page.keyboard.press("l")
    page.wait_for_selector(".viewer video.live-clip", state="attached")
    page.wait_for_function("document.querySelector('.viewer video.live-clip') && document.querySelector('.viewer video.live-clip').readyState >= 1")
    page.click(".viewer .live-play")  # a second press stops it
    page.wait_for_selector(".viewer video.live-clip", state="detached")
    page.keyboard.press("Escape")
    assert not page.errors


def test_changing_a_heic_says_it_becomes_a_jpg(page):  # noqa: F811
    page.wait_for_selector(".cell .live-badge")
    page.locator('.cell img[alt="IMG_0001.HEIC"]').click()
    page.click(".viewer button:text-is('Crop…')")
    page.wait_for_function("document.querySelector('.crop-img') && document.querySelector('.crop-img').naturalWidth > 0")
    page.click("button:has-text('Next: check it')")
    assert "saved as a high-quality JPG" in page.inner_text(".crop-jpg")
    page.check(".crop-sure input")
    page.click("button:has-text('Crop the photo file')")
    page.wait_for_selector(".viewer dd:text-is('IMG_0001.jpg')")
    page.click(".viewer button:text-is('Put the original back')")
    page.click("button:text-is('Put it back')")
    page.wait_for_selector(".viewer dd:text-is('IMG_0001.HEIC')")
    # turning the file asks first, too: there is no other question before it
    page.click(".viewer .rotate-tools button[aria-label='Turn right']")
    page.click("button:has-text('Save rotation')")
    page.wait_for_selector("text=Save the turned photo as a JPG?")
    page.click("button:text-is('Cancel')")
    assert page.locator(".viewer dd:text-is('IMG_0001.HEIC')").count() == 1
    page.click("button:has-text('Save rotation')")
    page.click("button:text-is('Save as a JPG')")
    page.wait_for_selector(".viewer dd:text-is('IMG_0001.jpg')")
    assert not page.errors
