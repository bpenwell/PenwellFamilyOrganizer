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


def test_picker_says_when_the_photo_drive_is_unplugged(page, tmp_path, monkeypatch):  # noqa: F811
    """It used to say "No photo library on the connected drives yet" and offer to scan another drive."""
    page.evaluate("api('/api/open', {volume_id: S.drive.volume_id})")
    page.wait_for_timeout(300)
    page.evaluate("api('/api/close', {})")
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", str(other))
    page.reload()
    page.wait_for_selector("text=The drive with your photos isn't plugged in.")
    assert page.errors == []


def test_a_small_window_never_scrolls_sideways(page):  # noqa: F811
    page.evaluate("S.lib.name = 'The Penny family photo drive'; showLibrary()")
    for w in (900, 800, 480):
        page.set_viewport_size({"width": w, "height": 600})
        for tab in ("photos", "manage", "people"):
            page.evaluate(f"openTab('{tab}')")
            page.wait_for_timeout(300)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (w, tab)


def test_a_page_that_could_not_load_offers_to_try_again(page):  # noqa: F811
    page.route("**/api/duplicates*", lambda r: r.fulfill(status=409, json={"error": "The drive isn't connected."}))
    page.evaluate("S.view = 'manage'; S.tool = 'dupes'; renderView()")
    page.wait_for_selector(".couldnt-load button:has-text('Try again')")
    page.unroute("**/api/duplicates*")
    page.click(".couldnt-load button")
    page.wait_for_selector("h2:has-text('Duplicates')")
