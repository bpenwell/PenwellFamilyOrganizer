"""Browser test for the Videos tab (videos.js). Skipped when Playwright or a Chromium build isn't installed."""
import os
import shutil

import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url  # noqa: F401  (fixture)

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")

needs_video = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="the sample drive has a video only when ffmpeg is on PATH")


@needs_video
def test_videos_tab_in_browser(app_url):  # noqa: F811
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
        pg.add_init_script("localStorage.setItem('fp.side', 'true')")
        pg.goto(app_url + "#/photos?mode=gallery")
        pg.wait_for_selector(".cell")
        pg.wait_for_load_state("networkidle")
        # the Photos tab leaves the video out and says where it is
        assert pg.locator(".cell .vid").count() == 0
        pg.wait_for_selector("#vidnote:not([hidden])")
        assert "1 video matches too" in pg.inner_text("#vidnote")
        # "Show videos here too" mixes it back in, and is remembered
        pg.locator("#side .facet", has_text="Show videos here too").click()
        pg.wait_for_selector(".cell .vid")
        assert pg.evaluate("localStorage.getItem('fp.withVideos')") == "true"
        pg.locator("#side .facet", has_text="Show videos here too").click()
        pg.wait_for_load_state("networkidle")
        pg.wait_for_function("document.querySelectorAll('.cell .vid').length === 0")

        # the Videos tab: a card with its length, opens in the viewer
        pg.click("#tabs button[data-tab=videos]")
        pg.wait_for_selector(".vcard")
        assert "#/videos" in pg.url
        assert pg.inner_text(".vcard .vlen") == "0:04"
        pg.click("#vside .yp-btn")
        assert "1996" in pg.inner_text("#vside .yp-rows")
        pg.click(".vcard .vthumb")
        pg.wait_for_selector(".viewer video")
        pg.keyboard.press("Escape")
        pg.wait_for_selector(".viewer", state="detached")
        # the header box searches videos on this tab
        pg.fill("header.top input[type=search]", "garden party")
        pg.wait_for_selector(".vgrid .empty")
        assert "q=garden" in pg.url
        pg.click("#vchips button.link")  # Clear all
        pg.wait_for_selector(".vcard")
        assert pg.input_value("header.top input[type=search]") == ""
        # a reload keeps the tab
        pg.reload()
        pg.wait_for_selector(".vcard")
        assert not errors, errors
        browser.close()
