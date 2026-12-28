"""Browser test for the dates inside the files (filedates.js). Skipped when Playwright or a Chromium build isn't installed."""
import os

from .manage_boxes import open_tool
from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page  # noqa: F401  (fixtures)


def test_dates_page_checks_shows_uses_and_undoes(page):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    c = lib.conn()
    ids = [r[0] for r in c.execute("SELECT id FROM photos WHERE date_source='exif' AND path LIKE 'Pictures/2005 Lake Trip/%' ORDER BY id").fetchall()]
    assert len(ids) > 1
    c.executemany("UPDATE photos SET taken_at='2026-12-20T10:00:00', date_source='file' WHERE id=?", [(i,) for i in ids])
    c.commit()
    page.evaluate("S.view = 'manage'; S.tool = null; renderView()")
    open_tool(page, "dates")
    page.click(".filedates-panel button:has-text('Check the dates of')")
    page.wait_for_function(f"document.querySelectorAll('.filedates-panel .pd-tile').length === {len(ids)}")
    assert "another date in their own file" in page.inner_text(".filedates-panel") and "July 4, 2005" in page.inner_text(".filedates-panel")
    if os.environ.get("SHOT"):
        page.screenshot(path=os.environ["SHOT"])
    page.locator(".filedates-panel .pd-tile input").first.uncheck()
    n = len(ids) - 1
    page.click(f".filedates-panel button:has-text('Use {'this date' if n == 1 else f'these {n} dates'}')")
    page.wait_for_function("document.querySelector('#toast').textContent.includes('Date fixed for')")
    page.wait_for_function("document.querySelectorAll('.filedates-panel .pd-tile').length === 1")
    assert not page.locator(".filedates-panel .pd-tile input").first.is_checked()  # as they left it
    assert c.execute("SELECT COUNT(*) FROM photos WHERE date_source='exif' AND taken_at LIKE '2005%' AND path LIKE '%Lake%'").fetchone()[0] == n
    page.click("#toast button:has-text('Undo')")
    page.wait_for_function(f"document.querySelectorAll('.filedates-panel .pd-tile').length === {len(ids)}")
    assert not page.errors
