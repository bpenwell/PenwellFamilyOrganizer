"""Browser tests for the first screen: picking a drive and opening it, with no bar on top and no scrollbar.

Run in headless Chromium; skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
from .test_app import env  # noqa: F401  (fixture)
from .test_ui_polish import app_url, page  # noqa: F401  (fixtures)

# how far the page can scroll, and how far the page's own background starts below the window's top edge
FIT = """() => { const e = document.documentElement;
  return [e.scrollHeight - e.clientHeight, e.scrollWidth - e.clientWidth, document.body.getBoundingClientRect().top]; }"""

# keeps the worst overflow seen on any frame, so a scrollbar that only flashes is caught too
WATCH = """() => { window.worst = 0; const e = document.documentElement;
  const look = () => { window.worst = Math.max(window.worst, e.scrollHeight - e.clientHeight); requestAnimationFrame(look); };
  look(); }"""


def test_drive_picker_and_opening_have_no_bar_and_no_scrollbar(page):  # noqa: F811
    page.evaluate("api('/api/close', {})")
    page.reload()
    page.wait_for_selector(".drive.lib button.primary")
    assert page.evaluate(FIT) == [0, 0, 0]
    page.evaluate(WATCH)

    held = []
    page.route("**/api/open", lambda route: held.append(route))
    page.click(".drive.lib button.primary")
    page.wait_for_function("document.querySelector('.drive.lib button.primary').textContent.includes('Opening')")
    page.wait_for_function("(document.querySelector('#workbar.on') || {textContent: ''}).textContent.includes('Opening your photos')")
    assert page.evaluate(FIT) == [0, 0, 0]
    assert page.evaluate("window.worst") == 0

    held[0].continue_()
    page.wait_for_selector(".hero-input")
    assert page.errors == []
