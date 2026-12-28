"""The drive under the library's name in the top bar: named in words, and what it says when it's pressed."""
from familyphotos import server

from .test_app import env  # noqa: F401
from .test_ui import app_url, page, playwright, settle  # noqa: F401


def chip(page, letter, label, library="Test"):  # noqa: F811
    page.evaluate("([a, b, c]) => { Object.assign(S.drive, {letter: a, label: b}); S.lib.name = c; showLibrary(); }", [letter, label, library])
    return " ".join(page.inner_text(".drive-chip").split())


def test_the_drive_is_never_only_a_letter(page):  # noqa: F811
    assert chip(page, "H:", "Seagate Backup") == "Seagate Backup (H:)"
    assert chip(page, "H:", "") == "Drive H:"
    assert chip(page, "H:", "sam's drive", "Sam's Drive") == "Drive H:"  # the library's name is right above it
    assert chip(page, "/Volumes/Seagate", "Seagate") == "Seagate"  # a Mac has no letters
    assert not page.errors


def test_a_long_name_keeps_its_letter_and_the_top_bar_fits(page):  # noqa: F811
    long = "Grandma Jo and Grandpa's Big Backup Drive"
    for w in (940, 1000, 1110, 1190, 1280, 1440):
        page.set_viewport_size({"width": w, "height": 760})
        chip(page, "H:", long, long + " 2")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), w
        inside = page.evaluate("""() => { const a = document.querySelector('.drive-letter').getBoundingClientRect(), b = document.querySelector('.lib-id').getBoundingClientRect(),
          c = document.querySelector('header.top .search').getBoundingClientRect(); return a.width > 10 && a.right <= b.right + 1 && (b.right <= c.left || b.bottom <= c.top + 5); }""")
        assert inside, w


def test_pressing_it_explains_the_drive_and_switches(page):  # noqa: F811
    chip(page, "H:", "Seagate Backup")
    page.click(".drive-chip")
    said = page.inner_text(".pop-menu")
    assert "Seagate Backup (H:)" in said and "Your photos are on this drive" in said and "free of" in said
    page.keyboard.press("Escape")
    assert page.locator(".pop-menu").count() == 0
    assert page.get_attribute(".drive-chip", "aria-expanded") == "false"
    page.click(".drive-chip")
    page.click(".pop-menu >> text=Switch drive")
    page.wait_for_selector(".picker .drive")
    assert server.STATE.lib is None
    assert not page.errors
