"""Browser test for Import › AirDrop: photos show as they come in, and Import brings them onto the drive."""
import json
import os

import pytest

from familyphotos import platforms

from .manage_boxes import by_hand, open_tool
from .test_airdrop import MAC, _photo, downloads  # noqa: F401  (fixture)
from .test_app import env  # noqa: F401  (fixture)
from .test_ui_phones import page  # noqa: F401  (fixture)

SHOTS = os.environ.get("IMPORT_SHOT_DIR")


def test_the_page(page, downloads, monkeypatch):  # noqa: F811
    d, mark = downloads
    if not MAC:
        monkeypatch.setattr(platforms, "mac_name", lambda: "Sam's Mac")
        assert page.evaluate("S.os") != "mac"
        open_tool(page, "phones")
        page.wait_for_selector(".ph-apps")
        assert page.locator(".ph-air-offer").count() == 0  # not offered where it can't work
        page.evaluate("() => { S.os = 'mac'; window.openPhones(); }")
    else:
        open_tool(page, "phones")
    by_hand(page)  # AirDrop is for a few photos too
    page.click(".ph-air-open")
    page.wait_for_selector(".ph-air .ph-none")
    if not MAC:
        assert "Sam's Mac" in page.locator(".ph-air .ph-how").inner_text()
    shot = lambda name: SHOTS and page.wait_for_timeout(400) is None and page.screenshot(path=os.path.join(SHOTS, name), full_page=True)  # noqa: E731
    shot("airdrop-1.png")
    for i in range(3):
        mark(_photo(d, f"IMG_{i}.jpg", (60 * i, 90, 200 - 50 * i), i + 1))
    page.wait_for_selector(".ph-go", timeout=20000)
    page.wait_for_function("document.querySelector('.ph-go').textContent === 'Import 3 photos'")
    shot("airdrop-2.png")
    mark(_photo(d, "IMG_9.jpg", (250, 90, 10), 9))  # one more, a moment later
    page.wait_for_function("(document.querySelector('.ph-go') || {}).textContent === 'Import 4 photos'", timeout=20000)
    page.click(".ph-go")
    page.wait_for_selector(".ph-see:enabled", timeout=60000)
    assert "4 photos saved to your drive" in page.locator(".ph-done-title").inner_text()
    assert "Downloads" in page.locator(".ph-air-left").inner_text()
    shot("airdrop-3.png")
    assert len(list(d.glob("*.jpg"))) == 4 and not page.errors


def test_other_computers_are_told_no(page):  # noqa: F811
    if MAC:
        pytest.skip("this is a Mac")
    r = page.evaluate("async () => { const r = await fetch('/api/phones/airdrop', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }); return [r.status, await r.text()]; }")
    assert r[0] in (403, 409), json.dumps(r)
